from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import FakeAgent, git, make_review, make_spec

from factory.errors import FactoryError
from factory.models import Review
from factory.runs import Runs

type MakeRuns = Callable[..., Runs]


def start(runs: Runs, repo: str | None = "app") -> dict[str, object]:
    return runs.start("dev-1", "Add a note", repo)


def test_approved_change_becomes_a_pull_request(
    root: Path, make_runs: MakeRuns
) -> None:
    runs = make_runs(FakeAgent())
    assert start(runs)["waiting_for"] == "spec"
    assert git(root / "app", "branch", "--show-current") == "main"

    result = runs.resume("DEV-1", "approve")

    assert result["status"] == "delivered"
    assert result["pr_url"] == "https://example.com/pr/1"
    assert result["iterations"] == 1
    assert result["list_price_usd"] == 1.5
    assert git(root / "app", "branch", "--show-current") == "main"
    assert git(root / "app.git", "show", "feature/dev-1:note.txt") == "ok"
    assert git(root / "app.git", "log", "-1", "--format=%B", "feature/dev-1") == (
        "Add the note"
    )
    log = (root / "gh.log").read_text()
    assert "--base=main --head=feature/dev-1 --title=🤖 Add the note" in log


def test_a_file_removed_by_the_worker_is_not_in_the_commit(
    root: Path, make_runs: MakeRuns
) -> None:
    runs = make_runs(FakeAgent(removes=["README.md"]))
    start(runs)

    assert runs.resume("DEV-1", "approve")["status"] == "delivered"

    remote = root / "app.git"
    files = git(remote, "ls-tree", "-r", "--name-only", "feature/dev-1")
    assert files.splitlines() == ["note.txt"]


def test_failed_command_goes_back_to_the_worker_without_the_reviewer(
    make_runs: MakeRuns,
) -> None:
    agent = FakeAgent(texts=["bad", "ok"])
    runs = make_runs(agent)
    start(runs)
    result = runs.resume("DEV-1", "approve")
    assert result["iterations"] == 2
    assert agent.count("reviewer") == 1
    assert "`grep -q ok note.txt` failed" in agent.calls[2][1]


@pytest.mark.parametrize(
    ("review", "reason"),
    [
        (make_review(met=False), "Not met: note.txt says ok"),
        (make_review(weakened=True), "Tests were weakened"),
    ],
)
def test_rejected_review_goes_back_to_the_worker(
    make_runs: MakeRuns, review: Review, reason: str
) -> None:
    agent = FakeAgent(texts=["ok 1", "ok 2"], reviews=[review, make_review()])
    runs = make_runs(agent)
    start(runs)
    assert runs.resume("DEV-1", "approve")["iterations"] == 2
    assert reason in agent.calls[3][1]


def test_a_blocked_worker_asks_the_user_without_spending_an_iteration(
    root: Path, make_runs: MakeRuns
) -> None:
    agent = FakeAgent(texts=["half", "ok"], blocks=["No permission to edit x"])
    runs = make_runs(agent, max_iterations=1)
    start(runs)
    paused = runs.resume("DEV-1", "approve")
    assert paused["waiting_for"] == "worker"
    assert paused["reason"] == "No permission to edit x"
    assert paused["actions"] == ["continue", "abandon"]
    assert paused["iterations"] == 1
    assert agent.count("reviewer") == 0
    assert git(root / "app", "branch", "--show-current") == "feature/dev-1"

    result = runs.resume("DEV-1", "continue", "Leave x out")
    assert result["status"] == "delivered"
    assert result["iterations"] == 1
    prompt = agent.calls[2][1]
    assert "The worker was blocked: No permission to edit x" in prompt
    assert "The user answered: Leave x out" in prompt


def test_a_blocked_iteration_keeps_why_it_started(make_runs: MakeRuns) -> None:
    agent = FakeAgent(texts=["bad", "half", "ok"], blocks=["", "No permission"])
    runs = make_runs(agent)
    start(runs)
    runs.resume("DEV-1", "approve")
    assert runs.resume("DEV-1", "continue")["iterations"] == 2
    prompt = agent.calls[3][1]
    steps = runs.journal.steps("DEV-1")
    assert [s["iteration"] for s in steps if s["title"] == "Worker blocked"] == [2]
    assert "`grep -q ok note.txt` failed" in prompt
    assert "The user answered: It is solved. Go on." in prompt


def test_the_limit_ends_the_run_with_a_draft_pull_request(
    root: Path, make_runs: MakeRuns
) -> None:
    agent = FakeAgent(texts=[f"bad {n}" for n in range(5)])
    runs = make_runs(agent)
    start(runs)
    result = runs.resume("DEV-1", "approve")

    assert result["status"] == "unresolved"
    assert "`grep -q ok note.txt` failed" in str(result["reason"])
    assert result["iterations"] == 5
    assert result["pr_url"] == "https://example.com/pr/1"
    # No agent is asked about more iterations, and nothing else runs
    assert agent.count("worker") == 5
    assert len(agent.calls) == 6
    assert git(root / "app", "branch", "--show-current") == "main"
    assert git(root / "app", "status", "--porcelain") == ""
    assert git(root / "app.git", "show", "feature/dev-1:note.txt") == "bad 4"
    log = (root / "gh.log").read_text()
    assert "--draft" in log
    assert "## Still missing" in log
    with pytest.raises(FactoryError, match="not waiting"):
        runs.resume("DEV-1", "abandon")


@pytest.mark.parametrize("cause", ["hook", "secret", "nothing"])
def test_the_limit_stashes_what_cannot_be_a_draft(
    root: Path, make_runs: MakeRuns, cause: str
) -> None:
    text = "bad"
    if cause == "hook":
        hook = root / "app" / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        text = "ok"
    agent = FakeAgent(texts=[text])
    if cause == "secret":
        agent.files = {".env": "TOKEN=1"}
    if cause == "nothing":
        agent.texts, agent.writes = [], False
    runs = make_runs(agent, max_iterations=1)
    start(runs)
    result = runs.resume("DEV-1", "approve")

    assert result["status"] == "unresolved"
    assert result["pr_url"] == ""
    assert git(root / "app", "branch", "--show-current") == "main"
    assert git(root / "app", "status", "--porcelain") == ""
    stashes = git(root / "app", "stash", "list")
    assert ("factory DEV-1" in stashes) is (cause != "nothing")
    assert not (root / "gh.log").exists()
    assert "feature" not in git(root / "app.git", "for-each-ref")


def test_abandoning_stashes_the_work_and_returns_to_the_base(
    root: Path, make_runs: MakeRuns
) -> None:
    runs = make_runs(FakeAgent(texts=["bad"]))
    start(runs)
    # The second iteration of the worker fails
    with pytest.raises(IndexError):
        runs.resume("DEV-1", "approve")
    failed = runs.journal.steps("DEV-1")[-1]
    assert (failed["title"], failed["iteration"]) == ("Step failed", 2)
    # Retrying a failed worker stays in its iteration
    with pytest.raises(IndexError):
        runs.retry("DEV-1")
    assert runs.report("DEV-1")["iterations"] == 2
    assert runs.resume("DEV-1", "abandon")["status"] == "abandoned"
    assert git(root / "app", "branch", "--show-current") == "main"
    assert git(root / "app", "status", "--porcelain") == ""
    assert "factory DEV-1" in git(root / "app", "stash", "list")
    assert git(root / "app", "show", "stash@{0}:note.txt") == "bad"


def test_a_prototype_goes_to_its_repo(root: Path, make_runs: MakeRuns) -> None:
    spec = make_spec(mode="prototype", path="prototypes/note")
    runs = make_runs(FakeAgent(specs=[spec]))
    assert start(runs, None)["repo"] == "lab"
    runs.resume("DEV-1", "approve")
    shown = git(root / "lab.git", "show", "feature/dev-1:prototypes/note/note.txt")
    assert shown == "ok"


def test_invalid_spec_is_rewritten_once(make_runs: MakeRuns) -> None:
    bad = make_spec(commands=["pytest && rm x"])
    agent = FakeAgent(specs=[bad, make_spec()])
    start(make_runs(agent))
    assert "uses shell characters" in agent.calls[1][1]
    assert "<previous_spec>" in agent.calls[1][1]
    assert "pytest && rm x" in agent.calls[1][1]

    with pytest.raises(FactoryError, match="invalid spec"):
        start(make_runs(FakeAgent(specs=[bad, bad])))


def test_a_prototype_needs_a_command(make_runs: MakeRuns) -> None:
    path = "prototypes/note"
    empty = make_spec(mode="prototype", path=path, commands=[])
    agent = FakeAgent(specs=[empty, make_spec(mode="prototype", path=path)])
    make_runs(agent).start("dev-1", "Add a note", None)
    assert "needs a command that proves it works" in agent.calls[1][1]


def test_uncommitted_changes_stop_the_run_before_any_agent(
    root: Path, make_runs: MakeRuns
) -> None:
    (root / "app" / "draft.txt").write_text("mine")
    agent = FakeAgent()
    with pytest.raises(FactoryError, match="uncommitted changes"):
        start(make_runs(agent))
    assert agent.calls == []
    assert (root / "app" / "draft.txt").read_text() == "mine"


def test_unpushed_commits_stay_out_of_the_branch(
    root: Path, make_runs: MakeRuns
) -> None:
    (root / "app" / "local.txt").write_text("mine")
    git(root / "app", "add", "-A")
    git(root / "app", "commit", "-qm", "Local")
    runs = make_runs(FakeAgent())
    start(runs)
    runs.resume("DEV-1", "approve")
    files = git(root / "app.git", "ls-tree", "--name-only", "feature/dev-1")
    assert files.split() == ["README.md", "note.txt"]


def test_the_commit_hook_is_a_check(root: Path, make_runs: MakeRuns) -> None:
    hook = root / "app" / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\ngrep -q clean note.txt || { echo lint; exit 1; }\n")
    hook.chmod(0o755)
    agent = FakeAgent(texts=["ok", "ok clean"])
    runs = make_runs(agent)
    start(runs)
    assert runs.resume("DEV-1", "approve")["iterations"] == 2
    assert "The commit hook failed:\nlint" in agent.calls[2][1]


def test_a_failed_delivery_can_be_retried_or_abandoned(
    root: Path, make_runs: MakeRuns
) -> None:
    hook = root / "app" / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    agent = FakeAgent()
    runs = make_runs(agent)
    start(runs)
    with pytest.raises(FactoryError, match="git push failed"):
        runs.resume("DEV-1", "approve")
    assert runs.report("DEV-1")["step"] == "deliver"

    hook.unlink()
    assert runs.retry("DEV-1")["status"] == "delivered"
    assert agent.count("worker") == 1


def test_a_stopped_run_can_be_abandoned(root: Path, make_runs: MakeRuns) -> None:
    runs = make_runs(FakeAgent(texts=[]))
    start(runs)
    with pytest.raises(IndexError):
        runs.resume("DEV-1", "approve")
    assert runs.resume("DEV-1", "abandon")["status"] == "abandoned"
    assert git(root / "app", "branch", "--show-current") == "main"


@pytest.mark.parametrize(
    ("action", "note", "message"),
    [("more", "", "not valid now"), ("revise", " ", "needs a note")],
)
def test_wrong_answers_are_refused(
    make_runs: MakeRuns, action: str, note: str, message: str
) -> None:
    runs = make_runs(FakeAgent())
    start(runs)
    with pytest.raises(FactoryError, match=message):
        runs.resume("DEV-1", action, note)
    assert runs.report("DEV-1")["waiting_for"] == "spec"


def test_a_repo_with_develop_only_starts_from_it(
    root: Path, make_runs: MakeRuns
) -> None:
    git(root / "app", "push", "-q", "origin", "main:develop")
    runs = make_runs(FakeAgent())
    with pytest.raises(FactoryError, match="Check out develop"):
        start(runs)
    git(root / "app", "switch", "-q", "develop")
    start(runs)
    runs.resume("DEV-1", "approve")
    assert "--base=develop" in (root / "gh.log").read_text()


def test_an_existing_feature_is_never_reused(root: Path, make_runs: MakeRuns) -> None:
    git(root / "app", "branch", "feature/dev-1")
    runs = make_runs(FakeAgent())
    start(runs)
    result = runs.resume("DEV-1", "approve")
    assert result["branch"] == "feature/dev-1-2"
