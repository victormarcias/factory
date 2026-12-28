import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import (
    FakeAgent,
    add_pr_agent,
    git,
    guide,
    make_review,
    make_spec,
    make_verdicts,
    set_reviews,
)
from pydantic import ValidationError

from factory.errors import FactoryError
from factory.git import Comment
from factory.graph import pull_request_body
from factory.journal import Journal
from factory.models import Kind, Reproduction, Review, Verdict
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


def bodies(root: Path, name: str) -> list[str]:
    found = json.loads((root / name).read_text())
    return [comment["body"] for comment in found]


def replies(root: Path) -> list[str]:
    return bodies(root, "replies.json")


def posted(root: Path) -> list[str]:
    return bodies(root, "posted.json")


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


def test_right_findings_are_fixed_and_pushed_to_the_same_pull_request(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, {"guide": guide("Bug", "Leak"), "inline": ["Rename"]}, CLEAN)
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        verdicts=[make_verdicts("correct", "correct", "style")],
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
    assert "🤖 Review finding discarded." in gh_log(root)
    # Only the finding that stays says why
    assert "**Why:** Reason 3" in gh_log(root)
    assert "Reason 1" not in gh_log(root)
    # An inline finding is answered in its thread, which already shows it, and
    # a discarded one stays open
    assert "pulls/1/comments/100/replies" in gh_log(root)
    assert not (root / "resolved.json").exists()
    assert "**Suggestion:** Rename" not in gh_log(root)
    # A finding without a thread gets a comment that holds it
    head = git(root / "app.git", "rev-parse", "feature/dev-1")
    notes = posted(root)
    assert [note.splitlines()[0] for note in notes] == [f"🤖 Fixed in {head}."] * 2
    assert "About Bug" in notes[0]
    assert "About Leak" in notes[1]
    # The reviewer sees the whole change of the pull request
    last = prompts_of(agent, "reviewer")[-1]
    assert "new file mode" in last
    assert "+ok 2" in last


@pytest.mark.parametrize("kind", ["style", "false"])
def test_a_discarded_finding_stays_open_with_why(
    root: Path, make_runs: MakeRuns, kind: Kind
) -> None:
    set_reviews(root, {"guide": guide(), "inline": ["Rename"]})
    agent = FakeAgent(verdicts=[make_verdicts(kind)])
    result = deliver(make_runs(agent))
    assert result["status"] == "delivered"
    assert result["iterations"] == 1
    assert agent.count("worker") == 1
    [reply] = replies(root)
    assert reply == "🤖 Review finding discarded.\n\n**Why:** Reason 1"
    assert not (root / "resolved.json").exists()


def test_each_finding_is_answered_once_where_it_is(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, {"guide": guide("Bug"), "inline": ["Rename", "Move"]})
    verdicts = make_verdicts("false", "style", "style")
    for verdict in verdicts.verdicts:
        verdict.reason = "Same reason"
    runs = make_runs(FakeAgent(verdicts=[verdicts]))
    deliver(runs)
    state = runs.state("DEV-1")
    # A repeated step
    runs.factory.apply_review(state)

    answered = json.loads((root / "replies.json").read_text())
    assert [reply["in_reply_to_id"] for reply in answered] == [100, 101]
    [note] = posted(root)
    assert "About Bug" in note


def test_only_the_worker_can_edit_and_run(root: Path, make_runs: MakeRuns) -> None:
    set_reviews(root, ONE)
    agent = FakeAgent(verdicts=[make_verdicts("false")])
    deliver(make_runs(agent))

    assert agent.permissions == [
        ("Spec", None),
        ("WorkerReport", ["grep -q ok note.txt"]),
        ("Review", None),
        ("Verdicts", None),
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


def test_the_review_of_a_fix_is_attended_like_the_first(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, ONE, {"guide": guide("Leak")}, CLEAN)
    agent = FakeAgent(
        texts=["ok 1", "ok 2", "ok 3"],
        reviews=[make_review(), make_review(), make_review()],
        verdicts=[make_verdicts("correct"), make_verdicts("correct")],
    )
    result = deliver(make_runs(agent))
    assert result["status"] == "delivered"
    assert result["iterations"] == 3
    assert remote_note(root) == "ok 3"
    assert gh_log(root).count("run list") == 3
    assert "About Leak" in prompts_of(agent, "worker")[2]


def test_the_reviews_never_go_past_the_iterations(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, *[ONE] * 5)
    agent = FakeAgent(
        texts=[f"ok {n}" for n in range(1, 6)],
        reviews=[make_review() for _ in range(5)],
        verdicts=[make_verdicts("correct") for _ in range(5)],
    )
    result = deliver(make_runs(agent))
    assert result["status"] == "unresolved"
    assert result["iterations"] == 5
    assert agent.count("worker") == 5
    assert remote_note(root) == "ok 5"
    assert gh_log(root).count("run list") == 5
    assert "left unfixed" in posted(root)[-1]


def test_fixed_threads_are_answered_and_resolved_after_the_push(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, {"guide": guide(), "inline": ["Rename"]}, CLEAN)
    (root / "fail_resolve").touch()
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        verdicts=[make_verdicts("correct")],
    )
    runs = make_runs(agent)
    with pytest.raises(FactoryError, match="Cannot resolve"):
        deliver(runs)
    assert runs.report("DEV-1")["step"] == "answer_fixes"
    assert runs.retry("DEV-1")["status"] == "delivered"

    head = git(root / "app.git", "rev-parse", "feature/dev-1")
    [reply] = json.loads((root / "replies.json").read_text())
    assert reply["body"] == f"🤖 Fixed in {head}."
    # The fix was already pushed when the reply was posted
    assert reply["pushed"] == head
    assert json.loads((root / "resolved.json").read_text()) == ["T100"]
    log = gh_log(root)
    assert log.index("comments/100/replies") < log.index("query=mutation")


@pytest.mark.parametrize(
    ("kind", "note"),
    [("architecture", "new ticket"), ("preexisting", "new ticket")],
)
def test_a_finding_for_a_ticket_is_asked_for_once(
    root: Path, make_runs: MakeRuns, kind: Kind, note: str
) -> None:
    set_reviews(root, ONE)
    (root / "fail_comment").touch()
    agent = FakeAgent(verdicts=[make_verdicts(kind)])
    facts: list[Mapping[str, object]] = []
    runs = make_runs(agent)
    journal = Journal(root / "journal.sqlite", facts.append)
    runs = Runs(replace(runs.factory, journal=journal), runs.checkpointer)
    with pytest.raises(FactoryError, match="Cannot comment"):
        deliver(runs)
    result = runs.retry("DEV-1")

    assert result["status"] == "delivered"
    assert agent.count("worker") == 1
    [ticket] = [fact for fact in facts if fact["fact"] == "new_ticket"]
    assert "About Bug" in str(ticket["finding"])
    assert ticket["kind"] == kind
    assert ticket["reason"] == "Reason 1"
    assert ticket["pr_url"] == "https://example.com/pr/1"
    [comment] = posted(root)
    assert note in comment


REPRODUCED = Reproduction(id=1, reproduced=True, tried="A test that failed")
NOT_REPRODUCED = Reproduction(id=1, reproduced=False, tried="A test that passed")


def test_a_reproduced_finding_is_fixed(root: Path, make_runs: MakeRuns) -> None:
    set_reviews(root, {"guide": guide(), "inline": ["Race"]}, CLEAN)
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        verdicts=[make_verdicts("unconfirmed")],
        reports=[[], [REPRODUCED]],
    )
    assert deliver(make_runs(agent))["status"] == "delivered"
    prompt = prompts_of(agent, "worker")[1]
    assert "<finding id=1 unconfirmed>" in prompt
    assert "write a test that reproduces it" in prompt
    assert "If it passes, delete the test" in prompt
    assert remote_note(root) == "ok 2"
    assert "Fixed in" in replies(root)[0]
    assert json.loads((root / "resolved.json").read_text()) == ["T100"]


def test_a_finding_that_is_not_reproduced_needs_no_change(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, {"guide": guide(), "inline": ["Race"]})
    agent = FakeAgent(
        texts=["ok", "ok"],
        verdicts=[make_verdicts("unconfirmed")],
        reports=[[], [NOT_REPRODUCED]],
    )
    runs = make_runs(agent)
    result = deliver(runs)

    assert result["status"] == "delivered"
    assert result["iterations"] == 2
    assert fix_commits(root) == "1"
    assert gh_log(root).count("run list") == 1
    # The change and the classification: there is nothing else to read
    assert agent.count("reviewer") == 2
    titles = [step["title"] for step in runs.journal.steps("DEV-1")]
    assert "Checks failed" not in titles
    assert "Fix pushed" not in titles
    [reply] = replies(root)
    assert reply == (
        "🤖 Review finding not reproduced.\n\n**What was tried:** A test that passed"
    )
    assert not (root / "resolved.json").exists()


@pytest.mark.parametrize(
    ("kinds", "reports"),
    [
        (("correct",), []),
        (("unconfirmed", "correct"), [NOT_REPRODUCED]),
        # The worker says nothing about the unconfirmed one
        (("unconfirmed",), []),
    ],
)
def test_an_iteration_that_leaves_work_undone_is_rejected(
    root: Path,
    make_runs: MakeRuns,
    kinds: tuple[Kind, ...],
    reports: list[Reproduction],
) -> None:
    set_reviews(root, {"guide": guide(*["Bug", "Leak"][: len(kinds)])})
    agent = FakeAgent(
        texts=["ok", "ok"],
        verdicts=[make_verdicts(*kinds)],
        reports=[[], reports],
    )
    result = deliver(make_runs(agent, max_iterations=2))
    assert result["status"] == "unresolved"
    assert fix_commits(root) == "1"


def test_an_unchecked_finding_without_iterations_is_noted(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, ONE)
    agent = FakeAgent(verdicts=[make_verdicts("unconfirmed")])
    result = deliver(make_runs(agent, max_iterations=1))
    assert result["status"] == "unresolved"
    assert "left unchecked" in posted(root)[0]


def test_a_repeated_finding_gets_the_same_answer(
    root: Path, make_runs: MakeRuns
) -> None:
    first: dict[str, object] = {
        "guide": guide("Dependency", "Bug"),
        "inline": ["Rename", "Race"],
    }
    second: dict[str, object] = {
        "guide": guide("Library"),
        "inline": ["Name it", "Still racy"],
    }
    set_reviews(root, first, second)
    verdicts = make_verdicts("architecture", "correct", "style", "unconfirmed")
    # The reviewer may class a repeated one differently: the first class counts
    again = make_verdicts("correct", "correct", "correct", repeats={1: 1, 2: 2, 3: 3})
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        verdicts=[verdicts, again],
        reports=[[], [NOT_REPRODUCED.model_copy(update={"id": 4})]],
    )
    facts: list[Mapping[str, object]] = []
    runs = make_runs(agent)
    journal = Journal(root / "journal.sqlite", facts.append)
    runs = Runs(replace(runs.factory, journal=journal), runs.checkpointer)
    result = deliver(runs)

    assert result["status"] == "delivered"
    assert agent.count("worker") == 2
    assert [fact["fact"] for fact in facts].count("new_ticket") == 1
    prompt = prompts_of(agent, "reviewer")[-1]
    assert "<earlier_finding number=1 kind=architecture>" in prompt
    assert "<earlier_finding number=2 kind=style>" in prompt
    assert "<earlier_finding number=3 kind=unconfirmed>" in prompt
    assert "Why it was not fixed: A test that passed" in prompt
    answered = replies(root)
    # Two answers of the first review, then the same two in the new threads
    assert answered[2:] == answered[:2]
    assert "new ticket" in posted(root)[-1]
    assert "Reason 1" in posted(root)[-1]
    assert not (root / "resolved.json").exists()


def test_the_reviewer_is_told_every_class(root: Path, make_runs: MakeRuns) -> None:
    set_reviews(root, ONE)
    agent = FakeAgent(verdicts=[make_verdicts("false")])
    deliver(make_runs(agent))
    prompt = prompts_of(agent, "reviewer")[-1]
    for kind in (
        "correct",
        "changes_spec",
        "architecture",
        "preexisting",
        "style",
        "false",
        "unconfirmed",
    ):
        assert f"- `{kind}`:" in prompt
    assert "by the spec, the code\nand the rules of the user and of the repo" in prompt
    assert "+ok" in prompt


def test_a_finding_that_changes_the_spec_goes_back_to_the_analyst(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, ONE, CLEAN)
    agent = FakeAgent(
        specs=[make_spec(), make_spec(criteria=["note.txt says ok 2"])],
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        verdicts=[make_verdicts("changes_spec")],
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
    set_reviews(root, ONE, CLEAN)
    agent = FakeAgent(
        specs=[make_spec(), make_spec(**changes)],
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        verdicts=[make_verdicts("changes_spec")],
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
    ("kind", "fixed"), [("correct", True), ("style", False), ("false", False)]
)
def test_the_class_decides_on_every_finding(
    root: Path, make_runs: MakeRuns, kind: Kind, fixed: bool
) -> None:
    set_reviews(root, {"guide": guide(security="Token in the log")}, CLEAN)
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        verdicts=[make_verdicts(kind)],
    )
    assert deliver(make_runs(agent))["status"] == "delivered"
    assert remote_note(root) == ("ok 2" if fixed else "ok 1")
    assert agent.count("worker") == (2 if fixed else 1)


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
    agent = FakeAgent(texts=texts, reviews=reviews, verdicts=[make_verdicts("correct")])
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
        verdicts=[make_verdicts("correct")],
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
    assert gh_log(root).count("Review finding left unfixed") == 1


def test_the_fixes_only_get_the_iterations_that_are_left(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, ONE)
    agent = FakeAgent(
        texts=["bad 1", "bad 2", "ok", "bad 3", "bad 4"],
        reviews=[make_review()],
        verdicts=[make_verdicts("correct")],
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
    review = ("Review received", "Review classified")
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
        texts=texts[rejected_by],
        reviews=reviews,
        verdicts=[make_verdicts("correct")],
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
    assert log.count("Review finding left unfixed") == 1
    assert "the run has no iterations left." in log
    assert "pr close" not in log


def test_a_rejection_of_a_fix_spends_the_last_iteration(
    root: Path, make_runs: MakeRuns
) -> None:
    set_reviews(root, ONE)
    agent = FakeAgent(
        texts=["ok 1", "ok x"],
        reviews=[make_review(), make_review(met=False)],
        verdicts=[make_verdicts("correct")],
    )
    result = deliver(make_runs(agent, max_iterations=2))

    assert result["status"] == "unresolved"
    assert result["iterations"] == 2
    assert agent.count("worker") == 2
    assert remote_note(root) == "ok 1"


def test_every_finding_needs_a_class(root: Path, make_runs: MakeRuns) -> None:
    set_reviews(root, {"guide": guide("Bug", "Leak")})
    unknown = make_verdicts("false", "false", repeats={1: 1})
    agent = FakeAgent(verdicts=[make_verdicts("false"), unknown])
    runs = make_runs(agent)
    with pytest.raises(FactoryError, match="did not classify every finding"):
        deliver(runs)
    agent.verdicts = [make_verdicts("false", "false")]
    assert runs.retry("DEV-1")["status"] == "delivered"


def test_an_unknown_class_is_refused() -> None:
    with pytest.raises(ValidationError):
        Verdict.model_validate({"id": 1, "kind": "minor", "reason": "Why"})


@pytest.mark.parametrize("stage", ["blocked", "stopped", "push"])
def test_abandoning_leaves_the_pull_request_open(
    root: Path, make_runs: MakeRuns, stage: str
) -> None:
    set_reviews(root, {"conclusion": "failure"} if stage == "stopped" else ONE)
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        verdicts=[make_verdicts("correct")],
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
