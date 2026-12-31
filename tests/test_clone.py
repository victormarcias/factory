from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import FakeAgent, git, guide, make_review, make_verdicts, set_reviews

from factory.errors import FactoryError
from factory.git import Repo
from factory.runs import Runs

type MakeRuns = Callable[..., Runs]


def start(runs: Runs) -> dict[str, object]:
    return runs.start("dev-1", "Add a note", "app")


def clone_of(root: Path) -> Path:
    return root / "clones" / "DEV-1" / "app"


def checkout(app: Path) -> tuple[str, str, str, dict[str, str]]:
    """Everything of the working tree and the index of a repo."""
    files = {
        str(file.relative_to(app)): file.read_text()
        for file in app.rglob("*")
        if file.is_file() and ".git" not in file.relative_to(app).parts
    }
    return (
        git(app, "branch", "--show-current"),
        git(app, "status", "--porcelain"),
        git(app, "diff", "--cached"),
        files,
    )


def make_dirty(app: Path, branch: str) -> None:
    git(app, "switch", "-qc", branch)
    (app / "README.md").write_text("changed")
    (app / "staged.txt").write_text("staged")
    git(app, "add", "staged.txt")
    (app / "note.txt").write_text("untracked")


def same_commit(root: Path) -> None:
    local = git(root / "app", "rev-parse", "feature/dev-1")
    assert local == git(root / "app.git", "rev-parse", "feature/dev-1")


@pytest.mark.parametrize("branch", ["draft", "feature/other"])
def test_a_dirty_checkout_is_left_as_it_was(
    root: Path, make_runs: MakeRuns, branch: str
) -> None:
    app = root / "app"
    make_dirty(app, branch)
    set_reviews(root, {"guide": guide("Bug")}, {"guide": guide()})
    agent = FakeAgent(
        texts=["ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        verdicts=[make_verdicts("correct")],
    )
    (app / ".github").mkdir()
    workflows = app / ".github" / "workflows"
    workflows.mkdir()
    (workflows / "review.yml").write_text("  - uses: the-pr-agent/pr-agent@v1\n")
    git(app, "add", ".github")
    git(app, "commit", "-qm", "Review", "--", ".github")
    git(app, "push", "-q", "origin", "HEAD:main")
    before = checkout(app)
    runs = make_runs(agent)
    start(runs)
    result = runs.resume("DEV-1", "approve")

    assert result["status"] == "delivered"
    assert checkout(app) == before
    assert git(root / "app.git", "show", "feature/dev-1:note.txt") == "ok 2"
    same_commit(root)
    assert not (root / "clones" / "DEV-1").exists()


def test_the_clone_is_made_before_the_spec_and_goes_with_an_abandon(
    root: Path, make_runs: MakeRuns
) -> None:
    (root / "app" / ".gitignore").write_text("*.env\n")
    git(root / "app", "add", "-A")
    git(root / "app", "commit", "-qm", "Ignore")
    git(root / "app", "push", "-q")
    (root / "app" / "local.env").write_text("TOKEN=1")
    agent = FakeAgent()
    runs = make_runs(agent)
    start(runs)

    assert agent.folders == [clone_of(root).resolve()]
    assert (clone_of(root) / ".gitignore").exists()
    assert not (clone_of(root) / "local.env").exists()

    runs.resume("DEV-1", "abandon")
    assert not (root / "clones" / "DEV-1").exists()


@pytest.mark.parametrize("hooks", ["", ".githooks", "absolute"])
def test_the_clone_has_the_origin_the_author_and_the_hooks(
    root: Path, hooks: str
) -> None:
    app = root / "app"
    git(app, "config", "user.name", "Local")
    git(app, "config", "user.email", "local@example.com")
    folder = app / ".git" / "hooks"
    if hooks:
        folder = app / ".githooks" if hooks == ".githooks" else root / "hooks"
        folder.mkdir()
        value = hooks if hooks == ".githooks" else str(folder)
        git(app, "config", "core.hooksPath", value)
    hook = folder / "pre-commit"
    hook.write_text("#!/bin/sh\necho ran\nexit 1\n")
    hook.chmod(0o755)
    clone = root / "clone"

    Repo(app).clone_to(clone)

    assert git(clone, "remote", "get-url", "origin") == str(root / "app.git")
    assert git(clone, "config", "user.name") == "Local"
    assert git(clone, "config", "user.email") == "local@example.com"
    result = Repo(clone).git("hook", "run", "pre-commit", check=False)
    assert result.code != 0
    assert "ran" in result.errors


def test_a_relative_origin_works_from_the_clone(root: Path) -> None:
    git(root / "app", "remote", "set-url", "origin", "../app.git")
    git(root / "app", "remote", "set-url", "--push", "origin", "../app.git")
    Repo(root / "app").clone_to(root / "deep" / "clone")
    for direction in ([], ["--push"]):
        url = git(root / "deep" / "clone", "remote", "get-url", *direction, "origin")
        assert Path(url) == (root / "app.git").resolve()


@pytest.mark.parametrize("cause", ["checked out", "own commits"])
def test_a_local_branch_that_cannot_move_is_left_alone(
    root: Path, make_runs: MakeRuns, cause: str
) -> None:
    app = root / "app"
    # The worker blocks, and meanwhile the user takes the name of the branch
    agent = FakeAgent(texts=["half", "ok"], blocks=["No"])
    runs = make_runs(agent)
    start(runs)
    runs.resume("DEV-1", "approve")
    git(app, "switch", "-qc", "feature/dev-1")
    if cause == "own commits":
        (app / "mine.txt").write_text("mine")
        git(app, "add", "-A")
        git(app, "commit", "-qm", "Mine")
        git(app, "switch", "-q", "main")
    mine = git(app, "rev-parse", "feature/dev-1")
    before = checkout(app)

    result = runs.resume("DEV-1", "continue")

    assert result["status"] == "delivered"
    assert git(app, "rev-parse", "feature/dev-1") == mine
    assert checkout(app) == before
    pushed = git(root / "app.git", "rev-parse", "feature/dev-1")
    assert git(app, "rev-parse", "origin/feature/dev-1") == pushed
    assert git(root / "app.git", "show", "feature/dev-1:note.txt") == "ok"
    warnings = [
        step
        for step in runs.journal.steps("DEV-1")
        if step["title"] == "Local branch not moved"
    ]
    assert len(warnings) == 1
    assert not (root / "clones" / "DEV-1").exists()


def test_abandoning_keeps_new_files_in_a_stash_of_the_local_repo(
    root: Path, make_runs: MakeRuns
) -> None:
    app = root / "app"
    make_dirty(app, "draft")
    before = checkout(app)
    agent = FakeAgent(blocks=["No"], files={"extra.txt": "new"})
    runs = make_runs(agent)
    start(runs)
    runs.resume("DEV-1", "approve")

    assert runs.resume("DEV-1", "abandon")["status"] == "abandoned"

    assert checkout(app) == before
    assert git(app, "stash", "list", "--format=%gs") == "factory DEV-1"
    assert git(app, "show", "stash@{0}:note.txt") == "ok"
    assert not (root / "clones" / "DEV-1").exists()


def test_the_clone_stays_when_the_work_cannot_be_copied(
    root: Path, make_runs: MakeRuns
) -> None:
    agent = FakeAgent(blocks=["No"])
    runs = make_runs(agent)
    start(runs)
    runs.resume("DEV-1", "approve")
    # A lock stops the local repo from writing its stash
    lock = root / "app" / ".git" / "refs" / "stash.lock"
    lock.write_text("")

    with pytest.raises(FactoryError, match="git stash failed"):
        runs.resume("DEV-1", "abandon")
    assert clone_of(root).exists()

    lock.unlink()
    assert runs.retry("DEV-1")["status"] == "abandoned"
    assert git(root / "app", "show", "stash@{0}:note.txt") == "ok"
    assert not (root / "clones" / "DEV-1").exists()


@pytest.mark.parametrize("action", ["start", "approve"])
def test_without_a_sandbox_no_agent_is_called(make_runs: MakeRuns, action: str) -> None:
    def missing() -> None:
        raise FactoryError("The sandbox is not available: no bwrap.")

    agent = FakeAgent()
    runs = make_runs(agent)
    if action == "approve":
        start(runs)
    calls = len(agent.calls)
    object.__setattr__(runs.factory, "check_sandbox", missing)

    work: Callable[[], object] = (
        (lambda: start(runs))
        if action == "start"
        else (lambda: runs.resume("DEV-1", "approve"))
    )
    with pytest.raises(FactoryError, match="no bwrap"):
        work()
    assert len(agent.calls) == calls
