import json
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import (
    FakeAgent,
    add_pr_agent,
    git,
    guide,
    make_review,
    make_scores,
    make_spec,
    set_reviews,
)
from pydantic import ValidationError

from factory.errors import FactoryError
from factory.git import Comment
from factory.graph import pull_request_body
from factory.models import Review, Score
from factory.review import (
    guide_findings,
    pr_agent_workflows,
    read_findings,
    table_findings,
)
from factory.runs import Runs
from factory.settings import ROOT

type MakeRuns = Callable[..., Runs]

CLEAN: dict[str, object] = {"guide": guide()}
ONE: dict[str, object] = {"guide": guide("Bug")}


@pytest.fixture(autouse=True)
def reviewed(root: Path) -> None:
    add_pr_agent(root)


def deliver(runs: Runs) -> dict[str, object]:
    runs.start("dev-1", "Add a note", "app")
    return runs.resume("DEV-1", "approve")


def current_branch(root: Path) -> str:
    return git(root / "app", "branch", "--show-current")


def remote_note(root: Path) -> str:
    return git(root / "app.git", "show", "feature/dev-1:note.txt")


def fix_commits(root: Path) -> str:
    return git(root / "app.git", "rev-list", "--count", "main..feature/dev-1")


def gh_log(root: Path) -> str:
    return (root / "gh.log").read_text()


def prompts_of(agent: FakeAgent, model: str) -> list[str]:
    return [prompt for name, prompt in agent.calls if name == model]


def test_without_pr_agent_nothing_waits(root: Path, make_runs: MakeRuns) -> None:
    (root / "app" / ".github" / "workflows" / "review.yml").write_text("name: CI")
    git(root / "app", "commit", "-qam", "CI")
    git(root / "app", "push", "-q")
    agent = FakeAgent()
    result = deliver(make_runs(agent))
    assert result["status"] == "delivered"
    assert result["pr_url"] == "https://example.com/pr/1"
    assert current_branch(root) == "main"
    assert len(agent.calls) == 3
    assert "run list" not in gh_log(root)
    assert "Review effort" not in gh_log(root)


def test_a_review_without_findings_ends_the_run(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, CLEAN)
    agent = FakeAgent()
    assert deliver(make_runs(agent))["status"] == "delivered"
    assert current_branch(root) == "main"
    assert len(agent.calls) == 3
    head = git(root / "app.git", "rev-parse", "feature/dev-1")
    assert f"--workflow=review.yml --commit={head}" in gh_log(root)


@pytest.mark.parametrize(
    ("review", "message"),
    [
        ({"conclusion": "failure"}, "review failed"),
        ({"conclusion": None}, "did not arrive"),
        # The run passed but left no review of this commit
        ({}, "did not arrive"),
    ],
)
def test_a_missing_review_stops_and_can_be_retried(
    root: Path, make_runs: MakeRuns, review: dict[str, object], message: str
) -> None:
    set_reviews(root, review)
    agent = FakeAgent()
    runs = make_runs(agent)
    with pytest.raises(FactoryError, match=message):
        deliver(runs)
    assert runs.report("DEV-1")["step"] == "await_review"
    assert current_branch(root) == "feature/dev-1"
    # Only a missing review is waited for, and for 15 minutes
    assert runs.factory.clock() == (0 if message == "review failed" else 900)

    set_reviews(root, CLEAN)
    assert runs.retry("DEV-1")["status"] == "delivered"
    assert len(agent.calls) == 3
    assert gh_log(root).count("pr create") == 1


def test_high_scores_are_fixed_and_pushed_to_the_same_pull_request(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, {"guide": guide("Bug", "Leak"), "inline": ["Rename"]}, CLEAN)
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        scores=[make_scores(7, 10, 4)],
    )
    result = deliver(make_runs(agent))

    assert result["status"] == "delivered"
    assert current_branch(root) == "main"
    assert remote_note(root) == "ok 2"
    assert fix_commits(root) == "2"
    assert gh_log(root).count("pr create") == 1
    worker = prompts_of(agent, "worker")[1]
    assert "About Bug" in worker
    assert "About Leak" in worker
    assert "Rename" not in worker
    assert "🤖 Review finding not fixed (score 4/10)" in gh_log(root)
    # Only the finding that stays says why
    assert "**Why:** Reason 3" in gh_log(root)
    assert "Reason 1" not in gh_log(root)
    # An inline finding is answered in its thread, which already shows it
    assert "pulls/1/comments/100/replies" in gh_log(root)
    assert "pr comment" not in gh_log(root)
    assert "**Suggestion:** Rename" not in gh_log(root)
    # The reviewer sees the whole change of the pull request
    last = prompts_of(agent, "reviewer")[-1]
    assert "new file mode" in last
    assert "+ok 2" in last


def test_low_scores_are_only_noted(root: Path, make_runs: MakeRuns) -> None:
    set_reviews(root, ONE)
    agent = FakeAgent(scores=[make_scores(1)])
    result = deliver(make_runs(agent))
    assert result["status"] == "delivered"
    assert result["iterations"] == 1
    assert agent.count("worker") == 1
    assert "not fixed (score 1/10)" in gh_log(root)


def test_each_finding_is_answered_once_where_it_is(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, {"guide": guide("Bug"), "inline": ["Rename", "Move"]})
    scores = make_scores(1, 2, 2)
    for score in scores.scores:
        score.reason = "Same reason"
    runs = make_runs(FakeAgent(scores=[scores]))
    deliver(runs)
    state = runs.state("DEV-1")
    # A repeated step
    runs.factory.apply_review(state)

    replies = json.loads((root / "replies.json").read_text())
    assert [reply["in_reply_to_id"] for reply in replies] == [100, 101]
    [note] = json.loads((root / "posted.json").read_text())
    assert "About Bug" in note["body"]


def test_only_the_worker_can_edit_and_run(root: Path, make_runs: MakeRuns) -> None:
    set_reviews(root, ONE)
    agent = FakeAgent(scores=[make_scores(1)])
    deliver(make_runs(agent))

    assert agent.permissions == [
        ("Spec", None),
        ("WorkerReport", ["grep -q ok note.txt"]),
        ("Review", None),
        ("Scores", None),
    ]
    roles = ["analyst", "worker", "reviewer", "reviewer"]
    assert [model for model, _ in agent.calls] == roles
    openings = ["analyst", "developer", "reviewer", "reviewer"]
    for (_, prompt), opening in zip(agent.calls, openings, strict=True):
        assert prompt.startswith(f"You are the {opening}.")


def test_the_reviewer_chooses_the_effort_of_the_review(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, CLEAN)
    agent = FakeAgent()
    deliver(make_runs(agent))
    assert "Ticket: DEV-1\nReview effort: high" in gh_log(root)
    [prompt] = prompts_of(agent, "reviewer")
    assert "note.txt says ok" in prompt
    assert "+ok" in prompt


def test_the_workflow_reads_the_effort_that_the_factory_writes() -> None:
    workflow = (ROOT / ".github" / "workflows" / "pr_agent.yml").read_text()
    body = pull_request_body("DEV-1", make_spec(), effort="high")
    assert f"'{body.splitlines()[-1]}') && 'high'" in workflow
    # Every other pull request gets the low effort
    assert "|| 'low' }}" in workflow


def test_a_fix_does_not_wait_for_another_review(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, ONE, {"conclusion": "failure"})
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        scores=[make_scores(8)],
    )
    result = deliver(make_runs(agent))
    assert result["status"] == "delivered"
    assert remote_note(root) == "ok 2"
    assert gh_log(root).count("run list") == 1
    # The change, the scores and the fix
    assert agent.count("reviewer") == 3


def test_a_finding_that_changes_the_spec_goes_back_to_the_analyst(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, ONE)
    agent = FakeAgent(
        specs=[make_spec(), make_spec(criteria=["note.txt says ok 2"])],
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        scores=[make_scores(8, changes_spec=True)],
    )
    result = deliver(make_runs(agent))

    assert result["status"] == "delivered"
    assert result["iterations"] == 2
    assert remote_note(root) == "ok 2"
    assert gh_log(root).count("pr create") == 1
    assert "About Bug" in prompts_of(agent, "analyst")[1]
    assert "note.txt says ok 2" in prompts_of(agent, "worker")[1]


@pytest.mark.parametrize(
    "changes",
    [
        {
            "questions": [
                {
                    "question": "Which?",
                    "context": "Open",
                    "options": [
                        {"answer": "A", "effect": "a"},
                        {"answer": "B", "effect": "b"},
                    ],
                }
            ]
        },
        # New commands are new permissions of the worker
        {"commands": ["test -f note.txt"]},
    ],
)
def test_a_revised_spec_with_something_to_decide_waits_for_the_user(
    root: Path, make_runs: MakeRuns, changes: dict[str, object]
) -> None:
    set_reviews(root, ONE)
    agent = FakeAgent(
        specs=[make_spec(), make_spec(**changes)],
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        scores=[make_scores(8, changes_spec=True)],
    )
    runs = make_runs(agent)

    assert deliver(runs)["waiting_for"] == "spec"
    assert agent.count("worker") == 1
    assert runs.resume("DEV-1", "approve")["status"] == "delivered"
    assert remote_note(root) == "ok 2"


def test_only_the_bot_comments_of_the_commit_are_findings() -> None:
    def comment(kind: str, body: str, commit: str = "new") -> Comment:
        return {
            "id": 7,
            "user": {"type": kind},
            "body": body,
            "updated_at": "2026-01-02T00:00:00Z",
            "path": "note.txt",
            "original_line": 1,
            "original_commit_id": commit,
        }

    since = "2026-01-02T00:00:00Z"
    comments = [comment("Bot", guide()), comment("User", guide("Person"))]
    inline = [
        comment("User", "**Suggestion:** Person"),
        comment("Bot", "**Suggestion:** Old", "old"),
        comment("Bot", "Unrelated"),
        comment("Bot", "**Suggestion:** Current"),
        comment("Bot", "Leak\n<!-- pr-agent-key-issue-location: 1 -->"),
    ]
    findings = read_findings(comments, inline, "new", since) or []
    assert [(f.id, f.text, f.comment_id) for f in findings] == [
        (1, "note.txt:1\n**Suggestion:** Current", 7),
        (2, "note.txt:1\nLeak\n<!-- pr-agent-key-issue-location: 1 -->", 7),
    ]
    assert read_findings([comment("User", guide())], [], "new", since) is None


@pytest.mark.parametrize(
    ("review", "value", "changes", "fixed"),
    [
        (ONE, 4, False, False),
        (ONE, 5, False, True),
        (ONE, 4, True, False),
        ({"guide": guide(security="Token in the log")}, 4, False, False),
        ({"guide": guide(security="Token in the log")}, 9, False, True),
    ],
)
def test_the_factory_decides_on_every_finding(
    root: Path,
    make_runs: MakeRuns,
    review: dict[str, object],
    value: int,
    changes: bool,
    fixed: bool,
) -> None:
    set_reviews(root, review)
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        scores=[make_scores(value, changes_spec=changes)],
    )
    assert deliver(make_runs(agent))["status"] == "delivered"
    assert remote_note(root) == ("ok 2" if fixed else "ok 1")
    assert ("Review finding not fixed" in gh_log(root)) is not fixed
    assert ("its fix changes the spec" in gh_log(root)) is changes


@pytest.mark.parametrize(
    ("texts", "reviews"),
    [
        (["ok 1", "bad", "ok 2"], [make_review(), make_review()]),
        (
            ["ok 1", "ok x", "ok 2"],
            [make_review(), make_review(met=False), make_review()],
        ),
    ],
)
def test_a_failed_fix_goes_back_to_the_worker_without_pushing(
    root: Path, make_runs: MakeRuns, texts: list[str], reviews: list[Review]
) -> None:
    set_reviews(root, ONE, CLEAN)
    agent = FakeAgent(texts=texts, reviews=reviews, scores=[make_scores(8)])
    result = deliver(make_runs(agent, max_iterations=3))
    assert result["status"] == "delivered"
    # The fix spends the iterations of the run
    assert result["iterations"] == 3
    assert agent.count("worker") == 3
    assert remote_note(root) == "ok 2"
    assert fix_commits(root) == "2"


def test_the_limit_of_a_fix_leaves_the_pull_request_as_it_was(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, ONE, CLEAN)
    agent = FakeAgent(
        texts=["ok 1", "bad"],
        reviews=[make_review()],
        scores=[make_scores(8)],
    )
    result = deliver(make_runs(agent, max_iterations=2))

    assert result["status"] == "unresolved"
    assert "`grep -q ok note.txt` failed" in str(result["reason"])
    assert result["pr_url"] == "https://example.com/pr/1"
    assert current_branch(root) == "main"
    assert remote_note(root) == "ok 1"
    assert fix_commits(root) == "1"
    assert gh_log(root).count("pr create") == 1
    assert git(root / "app", "show", "stash@{0}:note.txt") == "bad"
    # The pull request says that its finding stays
    assert gh_log(root).count("Review finding not fixed (score 8/10)") == 1


def test_the_fixes_only_get_the_iterations_that_are_left(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, ONE)
    agent = FakeAgent(
        texts=["bad 1", "bad 2", "ok", "bad 3", "bad 4"],
        reviews=[make_review()],
        scores=[make_scores(8)],
    )
    runs = make_runs(agent)
    result = deliver(runs)

    assert result["status"] == "unresolved"
    assert result["iterations"] == 5
    assert agent.count("worker") == 5
    assert remote_note(root) == "ok"
    steps = runs.journal.steps("DEV-1")
    worker = [(s["iteration"], s["title"]) for s in steps if s["stage"] == "Worker"]
    assert worker[1:] == [
        (1, "Change written"),
        (2, "Change written"),
        (3, "Change written"),
        (4, "Review findings fixed"),
        (5, "Review findings fixed"),
    ]
    review = ("Review received", "Review scored")
    assert [s["iteration"] for s in steps if s["title"] in review] == [3, 3]


@pytest.mark.parametrize("rejected_by", ["checks", "reviewer", "nothing"])
def test_findings_without_iterations_left_are_noted(
    root: Path, make_runs: MakeRuns, rejected_by: str
) -> None:
    """The pull request opens in the last iteration, after each kind of step back."""
    set_reviews(root, ONE)
    texts = {"checks": ["bad", "ok"], "reviewer": ["ok 0", "ok"], "nothing": ["ok"]}
    reviews = [make_review()]
    if rejected_by == "reviewer":
        reviews.insert(0, make_review(met=False))
    agent = FakeAgent(
        texts=texts[rejected_by], reviews=reviews, scores=[make_scores(8)]
    )
    limit = len(texts[rejected_by])
    result = deliver(make_runs(agent, max_iterations=limit))

    assert result["status"] == "unresolved"
    assert result["iterations"] == limit
    assert "About Bug" in str(result["reason"])
    assert result["pr_url"] == "https://example.com/pr/1"
    assert agent.count("worker") == limit
    assert current_branch(root) == "main"
    assert git(root / "app", "status", "--porcelain") == ""
    assert git(root / "app", "stash", "list") == ""
    assert remote_note(root) == "ok"
    assert fix_commits(root) == "1"
    log = gh_log(root)
    assert log.count("Review finding not fixed (score 8/10)") == 1
    assert "**Why:** The run has no iterations left to finish the fix." in log
    assert "pr close" not in log


def test_a_rejection_of_a_fix_spends_the_last_iteration(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, ONE)
    agent = FakeAgent(
        texts=["ok 1", "ok x"],
        reviews=[make_review(), make_review(met=False)],
        scores=[make_scores(8)],
    )
    result = deliver(make_runs(agent, max_iterations=2))

    assert result["status"] == "unresolved"
    assert result["iterations"] == 2
    assert agent.count("worker") == 2
    assert remote_note(root) == "ok 1"


def test_every_finding_needs_a_score(root: Path, make_runs: MakeRuns) -> None:
    set_reviews(root, {"guide": guide("Bug", "Leak")})
    agent = FakeAgent(scores=[make_scores(1), make_scores(1)])
    runs = make_runs(agent)
    with pytest.raises(FactoryError, match="did not score every finding"):
        deliver(runs)
    agent.scores = [make_scores(1, 1)]
    assert runs.retry("DEV-1")["status"] == "delivered"


@pytest.mark.parametrize("value", [0, 11])
def test_a_score_out_of_range_is_refused(value: int) -> None:
    with pytest.raises(ValidationError):
        Score(id=1, score=value, changes_spec=False, reason="Why")


@pytest.mark.parametrize("stage", ["blocked", "stopped", "push"])
def test_abandoning_leaves_the_pull_request_open(
    root: Path, make_runs: MakeRuns, stage: str
) -> None:
    set_reviews(root, {"conclusion": "failure"} if stage == "stopped" else ONE)
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        scores=[make_scores(8)],
        blocks=["", "No permission"] if stage == "blocked" else [],
    )
    runs = make_runs(agent, max_iterations=2)
    if stage == "push":
        # Only the first push gets through
        hook = root / "app" / ".git" / "hooks" / "pre-push"
        hook.write_text(
            f'#!/bin/sh\n[ -e "{root}/pushed" ] && exit 1\ntouch "{root}/pushed"\n'
        )
        hook.chmod(0o755)
    if stage in {"stopped", "push"}:
        with pytest.raises(FactoryError):
            deliver(runs)
    else:
        deliver(runs)

    result = runs.resume("DEV-1", "abandon")

    assert result["status"] == "abandoned"
    assert result["pr_url"] == "https://example.com/pr/1"
    assert current_branch(root) == "main"
    assert remote_note(root) == "ok 1"
    assert "pr close" not in gh_log(root)
    if stage != "stopped":
        assert git(root / "app", "show", "stash@{0}:note.txt") == "ok 2"


def test_only_a_workflow_that_uses_it_counts(tmp_path: Path) -> None:
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    (folder / "a.yaml").write_text("    uses: the-pr-agent/pr-agent@abc\n")
    (folder / "b.yml").write_text("# pr-agent is not set up\n")
    assert pr_agent_workflows(tmp_path) == ["a.yaml"]


def test_findings_keep_their_code() -> None:
    [security, bug] = guide_findings(guide("Bug", security="Leaks List<T>"))
    assert security == "Security concerns:\nLeaks List<T>"
    assert "**Bug**" in bug
    assert "<strong></td></tr>\n```" in bug


def test_the_table_of_suggestions_is_read() -> None:
    entry = (
        "<details><summary>{}</summary>\n\n___\n\n**Fix it**\n\n"
        "<details><summary>Suggestion importance[1-10]: 5</summary>\n\n"
        "Why</details></details>"
    )
    body = f"## PR Code Suggestions ✨\n{entry.format('One')}{entry.format('Two')}"
    old = f"#### Previous suggestions\n{entry.format('Old')}"
    assert table_findings(body + old) == ["One\n\n**Fix it**", "Two\n\n**Fix it**"]
