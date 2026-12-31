from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import FakeAgent, git, make_spec

from factory.errors import FactoryError
from factory.git import Repo, RunBranch
from factory.models import State
from factory.runs import Runs

WRONG_BRANCH = r"^app is on main, not on feature/dev-1\.$"


def snapshot(root: Path) -> list[str]:
    app = root / "app"
    return [
        git(app, "status", "--porcelain"),
        git(app, "branch", "--show-current"),
        git(app, "for-each-ref"),
        git(app, "stash", "list"),
        git(root / "app.git", "for-each-ref"),
    ]


ACTIONS: list[Callable[[RunBranch], object]] = [
    lambda run: run.verify(),
    lambda run: run.stage(),
    lambda run: run.staged_files(),
    lambda run: run.staged_diff(),
    lambda run: run.run_commit_hook(),
    lambda run: run.commit("Work"),
    lambda run: run.publish(),
    lambda run: run.abandon("Work"),
    lambda run: run.head(),
    lambda run: run.changed_files(),
    lambda run: run.snapshot(),
    lambda run: run.changes("HEAD", "HEAD"),
]


@pytest.mark.parametrize("action", ACTIONS)
def test_no_action_touches_another_branch(
    root: Path, action: Callable[[RunBranch], object]
) -> None:
    app = root / "app"
    git(app, "branch", "feature/dev-1")
    (app / "draft.txt").write_text("mine")
    before = snapshot(root)
    with pytest.raises(FactoryError, match=WRONG_BRANCH):
        action(RunBranch(Repo(app), "main", "feature/dev-1", Repo(app)))
    assert snapshot(root) == before
    assert not (root / "gh.log").exists()


def test_the_branch_follows_its_remote_one_only_after_the_push(root: Path) -> None:
    app, home = root / "app", Repo(root / "app")
    home.clone_to(root / "clone")
    clone = Repo(root / "clone")
    base, branch = clone.create_branch("DEV-1", home)
    upstream = ["for-each-ref", "--format=%(upstream:short)", f"refs/heads/{branch}"]
    assert git(clone.path, *upstream) == ""
    assert git(app, *upstream) == ""
    RunBranch(clone, base, branch, home).publish()
    assert git(app, *upstream) == f"origin/{branch}"


def test_the_reviewer_never_reads_another_branch(
    root: Path, make_runs: Callable[..., Runs]
) -> None:
    agent = FakeAgent()
    state = State(
        ticket="DEV-1",
        request="Add a note",
        requested_repo="app",
        repo=str(root / "app"),
        clone=str(root / "app"),
        base="main",
        branch="feature/dev-1",
        spec=make_spec(),
    )
    with pytest.raises(FactoryError, match=WRONG_BRANCH):
        make_runs(agent).factory.reviewer(state)
    assert agent.calls == []
