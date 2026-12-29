import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeAgent, make_spec
from test_dashboard import command_line, ended, serving, started

from factory.runs import Runs, Work

type MakeRuns = Callable[..., Runs]


def folder(runs: Runs) -> Path:
    return runs.journal.path.parent


def logs(runs: Runs) -> list[str]:
    return sorted(path.name for path in folder(runs).glob("*factory-log*"))


def read(runs: Runs, name: str = "DEV-1-factory-log.json") -> dict[str, Any]:
    return json.loads((folder(runs) / name).read_text())


def finish(runs: Runs, action: str = "approve") -> dict[str, Any]:
    """Serves a run to its end and returns the last state of the page."""

    def answered() -> Work:
        runs.start("dev-1", "Add a note", "app")
        return runs.answer("dev-1", action)

    with serving(runs, answered) as page:
        return page.state(ended)


@pytest.mark.parametrize(
    ("status", "action", "text"),
    [
        ("delivered", "approve", "ok"),
        ("unresolved", "approve", "bad"),
        ("abandoned", "abandon", "ok"),
    ],
)
def test_a_run_that_ends_leaves_its_log(
    make_runs: MakeRuns, status: str, action: str, text: str
) -> None:
    runs = make_runs(FakeAgent(texts=[text]), max_iterations=1)
    last = finish(runs, action)
    assert last["status"] == status
    assert logs(runs) == ["DEV-1-factory-log.json"]
    assert read(runs) == {**last, "version": 1}


def test_an_unfinished_run_has_no_log(
    root: Path, make_runs: MakeRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    hook = root / "app" / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    agent = FakeAgent()
    run = command_line(root, make_runs(agent), agent, monkeypatch)
    data = root / "data"

    with started(run, monkeypatch) as page:
        page.pause("spec")
        run("status", "dev-1")
        run("log", "dev-1")
        assert list(data.glob("*.json")) == []
        run("resume", "dev-1", "approve")
        stopped = page.pause("stopped")
        assert list(data.glob("*.json")) == []
        page.answer(stopped, "abandon")
        page.state(ended)

    assert [p.name for p in data.glob("*.json")] == ["DEV-1-factory-log.json"]


def test_the_written_log_opens_as_the_run_ended(
    root: Path, make_runs: MakeRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = FakeAgent()
    run = command_line(root, make_runs(agent), agent, monkeypatch)
    with started(run, monkeypatch) as page:
        page.pause("spec")
        run("resume", "dev-1", "approve")
        last = page.state(ended)

    file = root / "data" / "DEV-1-factory-log.json"
    run("log", "dev-1", "--file", str(file))
    html = (root / "data" / "DEV-1.html").read_text()
    line = next(x for x in html.splitlines() if "window.LOG =" in x)
    shown = json.loads(line.partition("window.LOG = ")[2].removesuffix(";"))
    assert shown.pop("version") == 1
    assert shown == last


def test_a_resumed_run_that_is_served_leaves_its_log(make_runs: MakeRuns) -> None:
    runs = make_runs(FakeAgent())
    runs.start("dev-1", "Add a note", "app")
    with serving(runs, lambda: runs.answer("dev-1", "approve")) as page:
        page.state(ended)
    assert read(runs)["status"] == "delivered"


def test_a_retried_run_that_is_served_leaves_its_log(
    root: Path, make_runs: MakeRuns
) -> None:
    hook = root / "app" / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    runs = make_runs(FakeAgent())
    runs.start("dev-1", "Add a note", "app")
    with pytest.raises(Exception, match="git push failed"):
        runs.resume("dev-1", "approve")
    hook.unlink()

    with serving(runs, lambda: runs.failed_step("dev-1")) as page:
        page.state(ended)

    assert read(runs)["status"] == "delivered"


def test_a_log_is_written_before_a_new_start_deletes_the_steps(
    make_runs: MakeRuns,
) -> None:
    runs = make_runs(FakeAgent(specs=[make_spec(), make_spec()]))
    runs.start("dev-1", "Add a note", "app")
    runs.resume("dev-1", "abandon")
    steps = runs.journal.steps("DEV-1")
    run = runs.journal.run_id("DEV-1")
    assert logs(runs) == []

    runs.start("dev-1", "Add a note", "app")

    log = read(runs)
    assert (log["status"], log["run"], log["steps"]) == ("abandoned", run, steps)
    assert log["title"] == "Add the note"


def test_a_run_cut_before_its_first_checkpoint_keeps_only_its_steps(
    make_runs: MakeRuns,
) -> None:
    runs = make_runs(FakeAgent(specs=[make_spec(), make_spec()]))
    runs.start("dev-1", "Add a note", "app")
    runs.resume("dev-1", "abandon")
    # The work of this run is never carried out
    runs.new_run("dev-1", "Cut", "app")
    steps = runs.journal.steps("DEV-1")
    run = runs.journal.run_id("DEV-1")

    runs.start("dev-1", "Add a note", "app")

    log = read(runs)
    assert (log["run"], log["steps"]) == (run, steps)
    assert (log["status"], log["title"], log["iteration"]) == ("stopped", "", 0)


def test_the_log_of_a_run_is_written_once(make_runs: MakeRuns) -> None:
    runs = make_runs(FakeAgent(specs=[make_spec(), make_spec()]))
    finish(runs, "abandon")
    (folder(runs) / "DEV-1-factory-log.json").unlink()

    runs.start("dev-1", "Add a note", "app")

    assert logs(runs) == []


def test_a_pending_log_is_never_overwritten(make_runs: MakeRuns) -> None:
    runs = make_runs(FakeAgent(specs=[make_spec() for _ in range(3)]))
    ids = [finish(runs, "abandon")["run"] for _ in range(3)]

    names = [
        "DEV-1-2-factory-log.json",
        "DEV-1-3-factory-log.json",
        "DEV-1-factory-log.json",
    ]
    assert logs(runs) == names
    assert [read(runs, name)["run"] for name in names] == ids
    assert len(set(ids)) == 3


def test_secrets_stay_out_of_the_log(
    root: Path, make_runs: MakeRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = FakeAgent(files={".env": "TOKEN=hidden"})
    run = command_line(root, make_runs(agent, max_iterations=1), agent, monkeypatch)
    with started(run, monkeypatch) as page:
        page.pause("spec")
        run("resume", "dev-1", "approve")
        page.state(ended)

    log = (root / "data" / "DEV-1-factory-log.json").read_text()
    assert ".env" in log
    assert "TOKEN=hidden" not in log
