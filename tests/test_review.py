from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest
from conftest import (
    FakeAgent,
    add_pr_agent,
    git,
    guide,
    make_review,
    make_scores,
    set_reviews,
)
from pydantic import ValidationError

from factory.errors import FactoryError
from factory.git import Comment
from factory.models import Finding, Review, Score
from factory.review import (
    guide_findings,
    pr_agent_workflows,
    read_findings,
    table_findings,
)
from factory.runs import Runs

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
    # Only a missing review is waited for, and for 10 minutes
    assert runs.factory.clock() == (0 if message == "review failed" else 600)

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
    assert "**Suggestion:** Rename" in gh_log(root)
    # The tester sees the whole change of the pull request
    tester = prompts_of(agent, "tester")[1]
    assert "new file mode" in tester
    assert "+ok 2" in tester


def test_low_scores_are_only_noted(root: Path, make_runs: MakeRuns) -> None:
    set_reviews(root, ONE)
    agent = FakeAgent(scores=[make_scores(1)])
    result = deliver(make_runs(agent))
    assert result["status"] == "delivered"
    assert result["rounds"] == 1
    assert agent.count("worker") == 1
    assert "not fixed (score 1/10)" in gh_log(root)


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
    roles = ["analyst", "worker", "tester", "analyst"]
    assert [model for model, _ in agent.calls] == roles
    openings = ["analyst", "developer", "tester", "analyst"]
    for (_, prompt), opening in zip(agent.calls, openings, strict=True):
        assert prompt.startswith(f"You are the {opening}.")


def test_the_review_of_an_older_commit_does_not_count(
    root: Path, make_runs: MakeRuns
) -> None:
    # The fix gets a successful run, but no review of its own
    set_reviews(root, ONE, {})
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        scores=[make_scores(8)],
    )
    runs = make_runs(agent)
    with pytest.raises(FactoryError, match="did not arrive"):
        deliver(runs)
    assert runs.report("DEV-1")["step"] == "await_review"
    assert remote_note(root) == "ok 2"


def test_only_the_bot_comments_of_the_commit_are_findings() -> None:
    def comment(kind: str, body: str, commit: str = "new") -> Comment:
        return {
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
    assert read_findings(comments, inline, "new", since) == [
        "note.txt:1\n**Suggestion:** Current",
        "note.txt:1\nLeak\n<!-- pr-agent-key-issue-location: 1 -->",
    ]
    assert read_findings([comment("User", guide())], [], "new", since) is None


@pytest.mark.parametrize(("value", "changes"), [(5, False), (6, False), (2, True)])
def test_the_user_decides(
    root: Path, make_runs: MakeRuns, value: int, changes: bool
) -> None:
    set_reviews(root, ONE)
    agent = FakeAgent(scores=[make_scores(value, changes_spec=changes)])
    result = deliver(make_runs(agent))
    assert result["waiting_for"] == "review"
    assert result["actions"] == ["decide", "abandon"]
    [finding] = cast(list[dict[str, object]], result["findings"])
    assert finding["score"] == value
    assert finding["changes_spec"] is changes
    assert "About Bug" in str(finding["text"])
    assert current_branch(root) == "feature/dev-1"


@pytest.mark.parametrize("value", [1, 9])
def test_a_security_finding_is_decided_by_the_user(
    root: Path, make_runs: MakeRuns, value: int
) -> None:
    set_reviews(root, {"guide": guide(security="Token in the log")})
    agent = FakeAgent(scores=[make_scores(value)])
    result = deliver(make_runs(agent))
    assert result["waiting_for"] == "review"
    [finding] = cast(list[dict[str, object]], result["findings"])
    assert "Token in the log" in str(finding["text"])


@pytest.mark.parametrize(
    ("text", "security"),
    [
        ("Security concerns:\nToken in the log", True),
        ("a.py:3\n**Suggestion:** Escape it [security, importance: 8]", True),
        ("a.py:3\n**Possible Security Issue**\n\nThe token leaks.", True),
        ("a.py:3\n**Possible Issue**\n\nThe security test fails.", False),
    ],
)
def test_security_findings_are_told_apart(text: str, security: bool) -> None:
    assert Finding(id=1, text=text).about_security is security


def test_each_finding_is_accepted_or_rejected(root: Path, make_runs: MakeRuns) -> None:
    set_reviews(root, {"guide": guide("Bug", "Leak")}, CLEAN)
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        scores=[make_scores(5, 6)],
    )
    runs = make_runs(agent)
    deliver(runs)
    wrong: list[tuple[list[int], list[int]]] = [
        ([1], []),
        ([1, 2], [2]),
        ([1], [3]),
    ]
    for accept, reject in wrong:
        with pytest.raises(FactoryError, match="once"):
            runs.resume("DEV-1", "decide", "", accept, reject)

    result = runs.resume("DEV-1", "decide", "", [1], [2])
    assert result["status"] == "delivered"
    worker = prompts_of(agent, "worker")[1]
    assert "About Bug" in worker
    assert "About Leak" not in worker
    assert "not fixed (score 6/10)" in gh_log(root)
    assert "score 5/10" not in gh_log(root)


def test_an_accepted_spec_change_becomes_a_criterion(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, ONE, CLEAN)
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review(criteria=2)],
        scores=[make_scores(9, changes_spec=True)],
    )
    runs = make_runs(agent)
    deliver(runs)
    result = runs.resume("DEV-1", "decide", "", [1])
    assert result["status"] == "delivered"
    for _, prompt in agent.calls[-2:]:
        assert "The review finding is resolved:" in prompt
    # The analyst wrote the spec once, and only scored afterwards
    assert agent.count("analyst") == 2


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
    result = deliver(make_runs(agent, max_rounds=2))
    assert result["status"] == "delivered"
    # The rounds of the fix start again from zero
    assert result["rounds"] == 2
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
    result = deliver(make_runs(agent, max_rounds=1))

    assert result["status"] == "unresolved"
    assert "`grep -q ok note.txt` failed" in str(result["reason"])
    assert result["pr_url"] == "https://example.com/pr/1"
    assert current_branch(root) == "main"
    assert remote_note(root) == "ok 1"
    assert fix_commits(root) == "1"
    assert gh_log(root).count("pr create") == 1
    assert git(root / "app", "show", "stash@{0}:note.txt") == "bad"


def test_the_third_review_is_only_noted(root: Path, make_runs: MakeRuns) -> None:
    set_reviews(root, ONE, ONE, {"guide": guide("Last", security="Open door")})
    agent = FakeAgent(
        texts=["ok 1", "ok 2", "ok 3"],
        reviews=[make_review(), make_review(), make_review()],
        scores=[make_scores(8), make_scores(8)],
    )
    result = deliver(make_runs(agent))
    assert result["status"] == "delivered"
    assert agent.count("worker") == 3
    assert agent.count("analyst") == 3
    assert remote_note(root) == "ok 3"
    assert "🤖 Review finding left pending:" in gh_log(root)
    assert "About Last" in gh_log(root)
    assert "Open door" in gh_log(root)
    assert current_branch(root) == "main"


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
        Score(id=1, score=value, changes_spec=False)


@pytest.mark.parametrize("stage", ["decision", "stopped", "push"])
def test_abandoning_leaves_the_pull_request_open(
    root: Path, make_runs: MakeRuns, stage: str
) -> None:
    set_reviews(root, {"conclusion": "failure"} if stage == "stopped" else ONE)
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        scores=[make_scores(5 if stage == "decision" else 8)],
    )
    runs = make_runs(agent, max_rounds=1)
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
    if stage == "push":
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
