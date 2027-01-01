import argparse
import json
import queue
import socket
import sqlite3
import threading
import time
from collections.abc import Callable, Generator, Mapping
from concurrent.futures import Future
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from http.client import HTTPConnection, HTTPResponse
from pathlib import Path
from typing import Any, SupportsIndex
from urllib.parse import urlsplit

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
from langgraph.checkpoint.sqlite import SqliteSaver

from factory import cli, dashboard
from factory.dashboard import (
    ICON,
    PAGE,
    PORT,
    Board,
    serve_run,
)
from factory.errors import FactoryError
from factory.journal import Journal
from factory.models import Spec
from factory.runs import Runs, Work
from factory.view import first_sentence, pr_link

type MakeRuns = Callable[..., Runs]
type State = dict[str, Any]


@dataclass
class Page:
    """Talks to the server like the page of the browser does."""

    url: str
    result: Future[dict[str, object]]
    stream: HTTPResponse | None = None

    @property
    def port(self) -> int:
        port = urlsplit(self.url).port
        assert port
        return port

    def request(
        self,
        method: str,
        path: str,
        body: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> HTTPResponse:
        connection = HTTPConnection("localhost", self.port, timeout=30)
        connection.request(method, path, body, headers or {})
        return connection.getresponse()

    def state(self, ready: Callable[[State], bool]) -> State:
        """Reads the events until one is ready."""
        if self.stream is None:
            self.stream = self.request("GET", "/events")
        while line := self.stream.readline():
            if line.startswith(b"data: "):
                state: State = json.loads(line[6:])
                if ready(state):
                    return state
        raise AssertionError(f"The events ended: {self.result.result(timeout=30)}")

    def pause(self, kind: str) -> State:
        def ready(state: State) -> bool:
            return bool(state["pause"]) and state["pause"]["kind"] == kind

        return self.state(ready)

    def post(
        self, reply: Mapping[str, object], **headers: str
    ) -> tuple[int, dict[str, str]]:
        sent = {"Content-Type": "application/json", "Origin": self.url, **headers}
        response = self.request("POST", "/answer", json.dumps(reply), sent)
        return response.status, json.loads(response.read())

    def answer(self, state: State, action: str, **more: object) -> None:
        reply = {"pause": state["pause"]["id"], "action": action, **more}
        assert self.post(reply) == (200, {})


def background(work: Callable[[], dict[str, object]]) -> Future[dict[str, object]]:
    """Runs in a daemon thread: a failed test never waits for its run."""
    result: Future[dict[str, object]] = Future()

    def target() -> None:
        try:
            result.set_result(work())
        except BaseException as error:
            result.set_exception(error)
            raise

    threading.Thread(target=target, daemon=True).start()
    return result


@contextmanager
def serving(runs: Runs, prepare: Callable[[], Work] | None = None) -> Generator[Page]:
    """An approved run in its own thread, on a free port."""
    urls: queue.Queue[str] = queue.Queue()

    def approved() -> Work:
        runs.start("dev-1", "Add a note", "app")
        return runs.answer("dev-1", "approve")

    result = background(
        lambda: serve_run(runs, "dev-1", prepare or approved, urls.put, 0)
    )
    yield Page(urls.get(timeout=30), result)
    result.result(timeout=30)


def titles(state: State) -> list[str]:
    return [f"{step['stage']}: {step['title']}" for step in state["steps"]]


def detail(state: State, title: str) -> dict[str, str]:
    step = next(s for s in state["steps"] if s["title"] == title)
    return {part["label"]: part["text"] for part in step["detail"]}


def ended(state: State) -> bool:
    return bool(state["ended"])


def collect(runs: Runs) -> tuple[Runs, list[Mapping[str, object]]]:
    facts: list[Mapping[str, object]] = []
    journal = Journal(runs.factory.journal.path, facts.append)
    factory = replace(runs.factory, journal=journal)
    return Runs(factory, runs.checkpointer), facts


def test_a_whole_run_is_followed_and_decided_from_the_page(
    root: Path, make_runs: MakeRuns
) -> None:
    add_pr_agent(root)
    set_reviews(root, {"guide": guide("Bug")}, {"guide": guide()})
    agent = FakeAgent(
        texts=["bad", "half", "ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        verdicts=[make_verdicts("correct")],
        blocks=["", "No permission"],
    )
    runs, facts = collect(make_runs(agent))

    with serving(runs) as page:
        blocked = page.pause("blocked")
        assert "No permission" in blocked["pause"]["happened"]
        assert blocked["pause"]["note"] is True
        page.answer(blocked, "continue", note="Skip it")

        last = page.state(ended)

    assert last["status"] == "delivered"
    assert last["pr_link"] == "https://example.com/pr/1"
    assert page.result.result(timeout=30)["status"] == "delivered"
    assert {step["stage"] for step in last["steps"]} == {
        "Spec",
        "Worker",
        "Checks",
        "Pre-Review",
        "Code Review",
        "Ready for Approval",
    }
    assert all(step["time"] > 0 for step in last["steps"])
    assert "note.txt says ok" in detail(last, "Spec written")["Criteria"]

    first = detail(last, "Change written")
    assert first["Why this iteration"] == "First build of the spec."
    assert first["Files touched"] == "note.txt"
    assert "+bad" in first["Changes in this iteration"]
    written = [s for s in last["steps"] if s["title"] == "Change written"]
    second = {part["label"]: part["text"] for part in written[1]["detail"]}
    assert "`grep -q ok note.txt` failed" in second["Why this iteration"]
    assert "The user answered: Skip it" in second["Why this iteration"]
    assert "-half" in second["Changes in this iteration"]
    assert "+ok 1" in second["Changes in this iteration"]
    assert (last["iteration"], last["limit"]) == (3, 5)
    assert [step["iteration"] for step in written] == [1, 2]

    assert [fact["fact"] for fact in facts] == [
        "spec_approved",
        "rejected",
        "stopped",
        "decision",
        "pull_request",
    ]
    assert facts[1]["iteration"] == 1
    assert git(root / "app.git", "show", "feature/dev-1:note.txt") == "ok 2"
    assert runs.factory.journal.steps("DEV-1") == last["steps"]


def test_a_failed_check_takes_the_page_back_to_the_worker(
    make_runs: MakeRuns,
) -> None:
    seen: list[tuple[object, str]] = []

    class Texts(list[str]):
        """The worker takes a text while its call is running."""

        def pop(self, index: SupportsIndex = -1) -> str:
            deadline = time.monotonic() + 5
            while (view := Board(runs, "dev-1").view())["stage"] != "Worker":
                if time.monotonic() > deadline:
                    break
                time.sleep(0.01)
            last = runs.factory.journal.steps("DEV-1")[-1]
            seen.append((view["stage"], last["title"]))
            return super().pop(index)

    runs, _ = collect(make_runs(FakeAgent(texts=Texts(["bad", "ok"]))))
    with serving(runs) as page:
        last = page.state(ended)

    assert seen[1] == ("Worker", "Checks failed")
    assert last["stage"] == ""


def test_a_failed_step_is_retried_from_the_page(
    root: Path, make_runs: MakeRuns
) -> None:
    hook = root / "app" / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    runs, facts = collect(make_runs(FakeAgent()))

    with serving(runs) as page:
        stopped = page.pause("stopped")
        assert "git push failed" in stopped["pause"]["happened"]
        assert [a["action"] for a in stopped["pause"]["actions"]] == [
            "retry",
            "abandon",
        ]
        assert "Code Review: Step failed" in titles(stopped)
        hook.unlink()
        page.answer(stopped, "retry")
        assert page.state(ended)["status"] == "delivered"

    assert [fact["fact"] for fact in facts] == [
        "spec_approved",
        "stopped",
        "decision",
        "pull_request",
    ]


def test_the_limit_reaches_the_page_as_unresolved(make_runs: MakeRuns) -> None:
    runs, facts = collect(make_runs(FakeAgent(texts=["bad"]), max_iterations=1))
    with serving(runs) as page:
        last = page.state(ended)
    assert last["status"] == "unresolved"
    assert "failed" in last["reason"]
    assert last["pr_link"] == "https://example.com/pr/1"
    assert [fact["fact"] for fact in facts] == [
        "spec_approved",
        "rejected",
        "pull_request",
        "stopped",
    ]


def test_answers_from_elsewhere_or_out_of_place_are_refused(
    root: Path, make_runs: MakeRuns
) -> None:
    hook = root / "app" / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    runs = make_runs(FakeAgent())
    with serving(runs) as page:
        stopped = page.pause("stopped")
        number = stopped["pause"]["id"]
        retry = {"pause": number, "action": "retry"}
        assert page.post(retry, Origin="http://evil.example")[0] == 403
        assert page.post(retry, Origin=f"http://127.0.0.1:{page.port}")[0] == 403
        assert page.post(retry, Host="evil.example")[0] == 403
        assert page.request("GET", "/events", headers={"Host": "a"}).status == 403
        no_origin = page.request("POST", "/answer", json.dumps(retry))
        assert no_origin.status == 403
        for reply in (
            {"pause": number, "action": "approve"},
            {"pause": number, "action": "continue"},
            {"pause": number, "action": "revise"},
            {"pause": number, "action": "retry", "iterations": 2},
        ):
            assert page.post(reply)[0] == 400, reply
        assert page.post({"pause": number + 1, "action": "retry"})[0] == 409
        assert runs.report("DEV-1")["status"] == "stopped"
        page.answer(stopped, "abandon")
        page.state(ended)


def test_the_server_listens_only_on_the_loopback(make_runs: MakeRuns) -> None:
    with serving(make_runs(FakeAgent())) as page:
        assert page.url == f"http://localhost:{page.port}"
        html = page.request("GET", "/")
        assert html.status == 200
        assert html.read() == PAGE.read_bytes()
        assert b'href="/favicon.png"' in PAGE.read_bytes()
        icon = page.request("GET", "/favicon.png")
        assert icon.getheader("Content-Type", "").startswith("image/png")
        assert icon.read() == ICON.read_bytes()
        page.state(ended)
    with pytest.raises(OSError, match="refused"):
        page.request("GET", "/")


def test_no_other_interface_is_served(make_runs: MakeRuns) -> None:
    with dashboard.serving(Board(make_runs(FakeAgent()), "dev-1"), 0) as server:
        assert server.socket.getsockname()[0] == "127.0.0.1"


@pytest.mark.parametrize("address", ["127.0.0.1", "0.0.0.0"])
def test_a_busy_port_stops_before_any_agent(
    root: Path, make_runs: MakeRuns, address: str
) -> None:
    agent = FakeAgent()
    runs = make_runs(agent)
    with socket.socket() as taken:
        taken.bind((address, 0))
        taken.listen()
        port = taken.getsockname()[1]
        with pytest.raises(FactoryError, match=f"Port {port} is busy"):
            serve_run(
                runs,
                "dev-1",
                lambda: runs.new_run("dev-1", "Add a note", "app"),
                lambda url: None,
                port,
            )
    assert agent.calls == []
    assert git(root / "app", "branch", "--list", "feature/*") == ""


def test_start_opens_the_page(
    root: Path,
    make_runs: MakeRuns,
    monkeypatch: pytest.MonkeyPatch,
    opened: list[str],
) -> None:
    agent = FakeAgent()
    run = command_line(root, make_runs(agent), agent, monkeypatch)
    with started(run, monkeypatch) as page:
        state = page.pause("spec")
        assert opened == [page.url]
        assert state["summary"] == "Adds a note."
        run("resume", "dev-1", "abandon")
        page.state(ended)


@pytest.mark.parametrize(
    ("text", "short"),
    [
        ("Adds a note.\nIt is short.", "Adds a note."),
        ("Adds a note\nto the app. It is short.", "Adds a note to the app."),
        ("Bumps to 1.2 today", "Bumps to 1.2 today"),
    ],
)
def test_the_header_shows_the_first_sentence(text: str, short: str) -> None:
    assert first_sentence(text) == short


def test_a_rejected_start_announces_no_page(make_runs: MakeRuns) -> None:
    runs = make_runs(FakeAgent())
    urls: list[str] = []
    with pytest.raises(FactoryError, match="The ticket is empty"):
        serve_run(
            runs, "dev-1", lambda: runs.new_run("dev-1", " ", "app"), urls.append, 0
        )
    assert urls == []


def command_line(
    root: Path,
    runs: Runs,
    agent: FakeAgent,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., dict[str, object]]:
    monkeypatch.setenv("PROJECTS_ROOT", str(root))
    monkeypatch.setattr(cli, "load_settings", lambda: runs.factory.settings)

    def cli_agent(timeout: float) -> FakeAgent:
        return agent

    monkeypatch.setattr(cli, "CliAgent", cli_agent)
    (root / "ticket.md").write_text("Add a note")

    def run(*arguments: str) -> dict[str, object]:
        if arguments[0] == "start":
            arguments += ("--repo", "app", "--file", str(root / "ticket.md"))
        options = cli.parser().parse_args(arguments)
        return cli.execute(options, root / "data", port=0)

    return run


type Run = Callable[..., dict[str, object]]


@contextmanager
def started(run: Run, monkeypatch: pytest.MonkeyPatch) -> Generator[Page]:
    """The page that `start` serves."""
    urls: queue.Queue[str] = queue.Queue()

    def announced(line: str) -> None:
        if line.startswith("Dashboard: "):
            urls.put(line.removeprefix("Dashboard: "))

    monkeypatch.setattr(cli, "log", announced)
    result = background(lambda: run("start", "dev-1"))
    yield Page(urls.get(timeout=30), result)
    result.result(timeout=30)
    assert urls.empty()


def test_the_page_is_open_while_the_analyst_writes(
    root: Path, make_runs: MakeRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    writing = threading.Event()

    class Specs(list[Spec]):
        """The analyst does not end until the page was seen."""

        def pop(self, index: SupportsIndex = -1) -> Spec:
            assert writing.wait(30)
            return super().pop(index)

    agent = FakeAgent(specs=Specs([make_spec()]))
    run = command_line(root, make_runs(agent), agent, monkeypatch)
    with started(run, monkeypatch) as page:
        state = page.state(lambda state: state["stage"] == "Spec")
        assert titles(state) == ["Spec: Ticket received"]
        assert detail(state, "Ticket received") == {"Ticket": "Add a note"}
        assert (state["status"], state["pause"]) == ("running", None)
        writing.set()
        page.pause("spec")
        run("resume", "dev-1", "abandon")
        assert page.state(ended)["status"] == "abandoned"


def test_the_spec_is_settled_in_the_chat_and_followed_on_the_page(
    root: Path,
    make_runs: MakeRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent = FakeAgent(specs=[make_spec(), make_spec()])
    run = command_line(root, make_runs(agent), agent, monkeypatch)

    with started(run, monkeypatch) as page:
        first = page.pause("spec")
        assert first["pause"]["actions"] == []
        with pytest.raises(FactoryError, match="needs a note"):
            run("resume", "dev-1", "revise")
        with pytest.raises(FactoryError, match=page.url):
            run("resume", "dev-2", "approve")
        sent = run("resume", "dev-1", "revise", "--note", "Short")
        assert (sent["status"], sent["url"]) == ("sent", page.url)

        second = page.state(
            lambda state: (
                bool(state["pause"]) and state["pause"]["id"] > first["pause"]["id"]
            )
        )
        assert "Short" in agent.calls[1][1]
        assert titles(second) == [
            "Spec: Ticket received",
            "Spec: Spec written",
            "Spec: Decision: revise",
            "Spec: Spec written",
        ]
        run("resume", "dev-1", "approve")
        last = page.state(ended)

    assert last["status"] == "delivered"
    assert "Spec: Spec approved" in titles(last)
    facts = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [fact["fact"] for fact in facts] == [
        "spec_written",
        "decision",
        "spec_written",
        "spec_approved",
        "pull_request",
    ]
    assert facts[0]["repo"] == "app"
    assert facts[0]["spec"]["criteria"] == make_spec().criteria


def test_a_failed_spec_is_retried_from_the_page(
    root: Path, make_runs: MakeRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = FakeAgent(specs=[])
    run = command_line(root, make_runs(agent), agent, monkeypatch)

    with started(run, monkeypatch) as page:
        stopped = page.pause("stopped")
        assert "`analyst` failed" in stopped["pause"]["happened"]
        agent.specs.append(make_spec())
        page.answer(stopped, "retry")
        page.pause("spec")
        run("resume", "dev-1", "abandon")
        page.state(ended)


def test_the_command_line_serves_an_approval_and_refuses_a_second_one(
    root: Path,
    make_runs: MakeRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent = FakeAgent(texts=["half", "ok"], blocks=["No permission"])
    runs = make_runs(agent)
    run = command_line(root, runs, agent, monkeypatch)
    urls: queue.Queue[str] = queue.Queue()
    monkeypatch.setattr(cli, "log", urls.put)
    # The process of this run ended while it waited for the approval
    (root / "data").mkdir()
    path = root / "data" / "runs.sqlite"
    with closing(sqlite3.connect(path, check_same_thread=False)) as connection:
        journal = Journal(path)
        factory = replace(runs.factory, journal=journal)
        Runs(factory, SqliteSaver(connection)).start("dev-1", "Add a note", "app")

    result = background(lambda: run("resume", "dev-1", "approve"))
    page = Page(urls.get(timeout=30).removeprefix("Dashboard: "), result)
    blocked = page.pause("blocked")

    for arguments in (("resume", "dev-1", "abandon"), ("retry", "dev-1")):
        with pytest.raises(FactoryError, match=f"already open.*{page.url}"):
            run(*arguments)
    assert run("status", "dev-1")["waiting_for"] == "worker"

    page.answer(blocked, "continue")
    page.state(ended)
    assert result.result(timeout=30)["status"] == "delivered"
    facts = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [fact["fact"] for fact in facts] == [
        "spec_approved",
        "stopped",
        "decision",
        "pull_request",
    ]
    steps = Journal(root / "data" / "runs.sqlite").steps("DEV-1")
    assert steps[-1]["title"] == "Ready to review"


def test_a_resumed_run_is_served_again(make_runs: MakeRuns) -> None:
    runs = make_runs(FakeAgent())
    runs.start("dev-1", "Add a note", "app")
    with serving(runs, lambda: runs.answer("dev-1", "approve")) as page:
        assert page.state(ended)["status"] == "delivered"


def test_each_run_has_its_own_id(make_runs: MakeRuns) -> None:
    runs = make_runs(FakeAgent(specs=[make_spec(), make_spec()]))
    runs.start("dev-1", "Add a note", "app")
    first = runs.journal.run_id("DEV-1")
    assert first
    runs.resume("dev-1", "abandon")
    runs.start("dev-1", "Add a note", "app")
    assert runs.journal.run_id("DEV-1") != first


@pytest.mark.parametrize(
    "arguments",
    [
        ["resume", "dev-1", "approve", "--iterations=2"],
        ["resume", "dev-1", "more"],
        ["resume", "dev-1", "respec"],
    ],
)
def test_the_limit_has_no_commands(arguments: list[str]) -> None:
    with pytest.raises(SystemExit):
        cli.parser().parse_args(arguments)


def test_the_result_is_one_json_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def execute(options: argparse.Namespace) -> dict[str, object]:
        return {"status": "delivered", "iterations": 1}

    monkeypatch.setattr(cli, "execute", execute)
    monkeypatch.setattr("sys.argv", ["factory", "status", "dev-1"])
    cli.main()
    assert capsys.readouterr().out == '{"status": "delivered", "iterations": 1}\n'


def test_secrets_stay_out_of_the_history(make_runs: MakeRuns) -> None:
    agent = FakeAgent(texts=["ok"], files={".env": "TOKEN=hidden"})
    runs = make_runs(agent, max_iterations=1)
    runs.start("dev-1", "Add a note", "app")
    runs.resume("dev-1", "approve")
    history = json.dumps(runs.factory.journal.steps("DEV-1"))
    assert ".env" in history
    assert "TOKEN=hidden" not in history


@pytest.mark.parametrize(
    ("url", "link"),
    [
        ("https://github.com/a/b/pull/3", "https://linear.review/a/b/pull/3"),
        ("https://example.com/pr/1", "https://example.com/pr/1"),
        ("", ""),
    ],
)
def test_the_pull_request_opens_in_the_review_tool(url: str, link: str) -> None:
    assert pr_link(url) == link


@pytest.mark.parametrize(
    "part",
    [
        # Stages, colors and themes
        '["Spec", "in"]',
        '["Checks", "data"]',
        '["Pre-Review", "client", "local"]',
        '["Code Review", "review", "GitHub"]',
        '["Ready for Approval", "out"]',
        "prefers-color-scheme: dark",
        # Only the steps of the chosen stage
        "step.dataset.stage !== view.stage",
        # Time, detail and what stays after a reload
        '"Courier New"',
        'element(opens ? "details" : "div", "", "step " + type)',
        "localStorage.setItem(key, JSON.stringify(view))",
        "JSON.parse(localStorage.getItem(key))",
        # A stage chosen before the key changes is saved under the new one
        "view = saved || { stage: view.stage, open: [] };\n          save();",
        'new EventSource("/events")',
        # Confetti, once
        'state.status !== "delivered" || localStorage.getItem(done)',
        # The links of the last stage
        '["PR", state.pr_link]',
        "[state.ticket, state.ticket_link]",
        # The counter next to the status, only once an iteration started
        "if (state.iteration) {",
        "` · ${state.iteration} of ${state.limit} iterations`",
        # A divider at each step back, which does not count as a drawn step
        "if (started && step.iteration > 1) {",
        'element("div", text, "iteration")',
        'byId("steps").querySelectorAll(".step").length',
        # Only between visible steps
        "nodes.slice(0, index).some(shown) &&",
        "nodes.slice(index + 1).some(shown)",
    ],
)
def test_the_page_has(part: str) -> None:
    assert part in PAGE.read_text()


def test_the_log_opens_the_page_of_a_past_run(
    root: Path,
    make_runs: MakeRuns,
    monkeypatch: pytest.MonkeyPatch,
    opened: list[str],
) -> None:
    agent = FakeAgent()
    run = command_line(root, make_runs(agent), agent, monkeypatch)
    with started(run, monkeypatch) as page:
        page.pause("spec")
        run("resume", "dev-1", "approve")
        last = page.state(ended)
    shown = root / "data" / "DEV-1.html"

    def logged() -> State:
        line = next(x for x in shown.read_text().splitlines() if "window.LOG =" in x)
        return json.loads(line.partition("window.LOG = ")[2].removesuffix(";"))

    assert run("log", "dev-1")["status"] == "shown"
    assert logged() == last
    assert opened[-1] == shown.resolve().as_uri()

    file = root / "log.json"
    file.write_text(json.dumps({**last, "title": "</script>"}))
    run("log", "dev-1", "--file", str(file))
    assert logged()["title"] == "</script>"
    assert shown.read_text().count("</script>") == PAGE.read_text().count("</script>")

    file.write_text("not a log")
    with pytest.raises(FactoryError, match="is not a log"):
        run("log", "dev-1", "--file", str(file))
    with pytest.raises(FactoryError, match="has no run"):
        run("log", "dev-2")


def test_a_history_saved_without_iterations_is_read(make_runs: MakeRuns) -> None:
    runs = make_runs(FakeAgent())
    runs.start("dev-1", "Add a note", "app")
    old = '{"time": 1, "stage": "Worker", "title": "Old", "detail": [], "url": ""}'
    with runs.journal.database() as database:
        database.execute(
            "INSERT INTO steps (ticket, step) VALUES (?, ?)", ("DEV-1", old)
        )

    last = runs.journal.steps("DEV-1")[-1]
    assert (last["title"], last["iteration"]) == ("Old", 0)
    # Before the first iteration there is no counter
    view = Board(runs, "dev-1").view()
    assert (view["iteration"], view["limit"]) == (0, 0)


def test_the_port_of_the_dashboard() -> None:
    assert PORT == 8001
