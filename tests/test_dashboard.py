import argparse
import json
import queue
import socket
import threading
from collections.abc import Callable, Generator, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from http.client import HTTPConnection, HTTPResponse
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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

from factory import cli, dashboard
from factory.dashboard import PAGE, PORT, Board, pr_link, serve_run
from factory.errors import FactoryError
from factory.journal import Journal
from factory.models import Question
from factory.runs import Runs, Work

type MakeRuns = Callable[..., Runs]
type State = dict[str, Any]

QUESTION = Question.model_validate(
    {
        "question": "Which format?",
        "context": "The ticket names none.",
        "options": [
            {"answer": "Plain", "effect": "A text file."},
            {"answer": "Rich", "effect": "A table."},
        ],
    }
)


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
        connection = HTTPConnection("127.0.0.1", self.port, timeout=30)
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


@contextmanager
def serving(runs: Runs, prepare: Callable[[], Work] | None = None) -> Generator[Page]:
    """A run in its own thread, on a free port."""
    urls: queue.Queue[str] = queue.Queue()

    def first() -> Work:
        return runs.new_run("dev-1", "Add a note", "app")

    pool = ThreadPoolExecutor(max_workers=1)
    result = pool.submit(serve_run, runs, "dev-1", prepare or first, urls.put, 0)
    yield Page(urls.get(timeout=30), result)
    result.result(timeout=30)
    pool.shutdown()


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
        texts=["bad", "ok 1", "ok 2"],
        reviews=[make_review(), make_review()],
        scores=[make_scores(5)],
    )
    runs, facts = collect(make_runs(agent))

    with serving(runs) as page:
        spec = page.pause("spec")
        assert spec["status"] == "waiting"
        assert titles(spec) == ["Spec: Spec written"]
        page.answer(spec, "approve")

        review = page.pause("review")
        [finding] = review["pause"]["findings"]
        assert "About Bug" in finding["text"]
        assert "score 5/10" in finding["happened"]
        assert finding["fix"]
        assert finding["leave"]
        page.answer(review, "decide", accept=[finding["id"]], reject=[])

        last = page.state(ended)

    assert last["status"] == "delivered"
    assert last["pr_link"] == "https://example.com/pr/1"
    assert page.result.result(timeout=30)["status"] == "delivered"
    assert {step["stage"] for step in last["steps"]} == {
        "Spec",
        "Worker",
        "Checks",
        "QA",
        "PR",
    }
    assert all(step["time"] > 0 for step in last["steps"])
    assert "note.txt says ok" in detail(last, "Spec written")["Criteria"]

    first = detail(last, "Round 1")
    assert first["Why this round"] == "First build of the spec."
    assert first["Files touched"] == "note.txt"
    assert "+bad" in first["Changes in this round"]
    second = detail(last, "Round 2")
    assert "`grep -q ok note.txt` failed" in second["Why this round"]
    assert "-bad" in second["Changes in this round"]
    assert "+ok 1" in second["Changes in this round"]

    assert [fact["fact"] for fact in facts] == [
        "spec_approved",
        "rejected",
        "pull_request",
        "decision",
    ]
    assert facts[1]["round"] == 1
    assert git(root / "app.git", "show", "feature/dev-1:note.txt") == "ok 2"
    assert runs.factory.journal.steps("DEV-1") == last["steps"]


def test_chosen_options_reach_the_po_as_the_note(make_runs: MakeRuns) -> None:
    asked = make_spec(questions=[QUESTION.model_dump()])
    agent = FakeAgent(specs=[asked, asked, make_spec()])
    runs, facts = collect(make_runs(agent))

    with serving(runs) as page:
        spec = page.pause("spec")
        [question] = spec["pause"]["questions"]
        assert question["context"] == "The ticket names none."
        assert question["options"][1] == {"answer": "Rich", "effect": "A table."}
        pause = spec["pause"]
        assert pause["happened"]
        assert pause["changes"]
        assert all(action["effect"] for action in pause["actions"])

        # Options alone are enough
        page.answer(spec, "revise", answers={"0": 1})
        again = page.state(lambda s: bool(s["pause"]) and s["pause"]["id"] == 2)
        assert "Which format?\nRich" in agent.calls[1][1]

        page.answer(again, "revise", answers={"0": 0}, note="Keep it short")
        third = page.state(lambda s: bool(s["pause"]) and s["pause"]["id"] == 3)
        assert "Which format?\nPlain\n\nKeep it short" in agent.calls[2][1]

        page.answer(third, "abandon")
        assert page.state(ended)["status"] == "abandoned"

    assert [fact["fact"] for fact in facts] == ["decision"] * 3


def test_a_failed_step_is_retried_from_the_page(
    root: Path, make_runs: MakeRuns
) -> None:
    hook = root / "app" / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    runs, facts = collect(make_runs(FakeAgent()))

    with serving(runs) as page:
        page.answer(page.pause("spec"), "approve")
        stopped = page.pause("stopped")
        assert "git push failed" in stopped["pause"]["happened"]
        assert [a["action"] for a in stopped["pause"]["actions"]] == [
            "retry",
            "abandon",
        ]
        assert "PR: Step failed" in titles(stopped)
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
    runs, facts = collect(make_runs(FakeAgent(texts=["bad"]), max_rounds=1))
    with serving(runs) as page:
        page.answer(page.pause("spec"), "approve")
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
    make_runs: MakeRuns,
) -> None:
    runs = make_runs(FakeAgent())
    with serving(runs) as page:
        spec = page.pause("spec")
        number = spec["pause"]["id"]
        approve = {"pause": number, "action": "approve"}
        assert page.post(approve, Origin="http://evil.example")[0] == 403
        assert page.post(approve, Origin=f"http://localhost:{page.port}")[0] == 403
        assert page.post(approve, Host="evil.example")[0] == 403
        assert page.request("GET", "/events", headers={"Host": "a"}).status == 403
        no_origin = page.request("POST", "/answer", json.dumps(approve))
        assert no_origin.status == 403
        for reply in (
            {"pause": number, "action": "retry"},
            {"pause": number, "action": "decide"},
            {"pause": number, "action": "revise"},
            {"pause": number, "action": "revise", "answers": {"0": 0}},
            {"pause": number, "action": "approve", "rounds": 2},
        ):
            assert page.post(reply)[0] == 400, reply
        assert page.post({"pause": number + 1, "action": "approve"})[0] == 409
        assert runs.report("DEV-1")["waiting_for"] == "spec"
        page.answer(spec, "abandon")
        page.state(ended)


def test_the_server_listens_only_on_the_loopback(make_runs: MakeRuns) -> None:
    with serving(make_runs(FakeAgent())) as page:
        assert page.url == f"http://127.0.0.1:{page.port}"
        html = page.request("GET", "/")
        assert html.status == 200
        assert html.read() == PAGE.read_bytes()
        page.answer(page.pause("spec"), "abandon")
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


def test_the_command_line_serves_a_dead_run_and_refuses_a_second_one(
    root: Path,
    make_runs: MakeRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent = FakeAgent()
    runs = make_runs(agent)
    monkeypatch.setenv("PROJECTS_ROOT", str(root))
    monkeypatch.setattr(cli, "load_settings", lambda: runs.factory.settings)

    def cli_agent(timeout: float) -> FakeAgent:
        return agent

    monkeypatch.setattr(cli, "CliAgent", cli_agent)
    data = root / "data"

    def run(*arguments: str) -> dict[str, object]:
        options = cli.parser().parse_args(arguments)
        return cli.execute(options, data, port=0)

    ticket = root / "ticket.md"
    ticket.write_text("Add a note")
    urls: queue.Queue[str] = queue.Queue()
    monkeypatch.setattr(cli, "log", urls.put)
    start = ("start", "dev-1", "--repo", "app", "--file", str(ticket))
    pool = ThreadPoolExecutor(max_workers=1)
    result = pool.submit(run, *start)
    page = Page(urls.get(timeout=30).removeprefix("Dashboard: "), result)
    spec = page.pause("spec")

    for arguments in (("resume", "dev-1", "approve"), ("retry", "dev-1")):
        with pytest.raises(FactoryError, match=page.url):
            run(*arguments)
    assert run("status", "dev-1")["waiting_for"] == "spec"

    page.answer(spec, "approve")
    page.state(ended)
    assert result.result(timeout=30)["status"] == "delivered"
    pool.shutdown()
    facts = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [fact["fact"] for fact in facts] == ["spec_approved", "pull_request"]
    steps = Journal(data / "runs.sqlite").steps("DEV-1")
    assert steps[-1]["title"] == "Ready to review"


def test_a_resumed_run_is_served_again(make_runs: MakeRuns) -> None:
    runs = make_runs(FakeAgent())
    runs.start("dev-1", "Add a note", "app")
    with serving(runs, lambda: runs.answer("dev-1", "approve")) as page:
        assert page.state(ended)["status"] == "delivered"


def test_the_run_has_an_id_before_its_first_step(make_runs: MakeRuns) -> None:
    runs = make_runs(FakeAgent(specs=[make_spec(), make_spec()]))
    write = threading.Event()

    def prepare() -> Work:
        work = runs.new_run("dev-1", "Add a note", "app")

        def held() -> None:
            assert write.wait(30)
            work()

        return held

    ids: list[str] = []
    for _ in range(2):
        write.clear()
        with serving(runs, prepare) as page:
            early = page.state(lambda s: True)
            assert early["steps"] == []
            assert early["run"]
            # A reload finds the same run, so the same saved view
            reloaded = Page(page.url, page.result)
            assert reloaded.state(lambda s: True)["run"] == early["run"]
            write.set()
            spec = page.pause("spec")
            assert spec["run"] == early["run"]
            page.answer(spec, "abandon")
            page.state(ended)
        ids.append(early["run"])
    assert ids[0] != ids[1]


@pytest.mark.parametrize(
    "arguments",
    [
        ["resume", "dev-1", "approve", "--rounds=2"],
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
        return {"status": "delivered", "rounds": 1}

    monkeypatch.setattr(cli, "execute", execute)
    monkeypatch.setattr("sys.argv", ["factory", "status", "dev-1"])
    cli.main()
    assert capsys.readouterr().out == '{"status": "delivered", "rounds": 1}\n'


def test_secrets_stay_out_of_the_history(make_runs: MakeRuns) -> None:
    agent = FakeAgent(texts=["ok"], files={".env": "TOKEN=hidden"})
    runs = make_runs(agent, max_rounds=1)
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
        # Stages, colors, legend and themes
        '["Spec", "client"]',
        '["Checks", "logic"]',
        '["PR", "out"]',
        "prefers-color-scheme: dark",
        "Person<span",
        # Only the steps of the chosen stage
        "step.dataset.stage !== view.stage",
        # Time, detail and what stays after a reload
        '"Courier New"',
        'element("details")',
        "localStorage.setItem(key, JSON.stringify(view))",
        "JSON.parse(localStorage.getItem(key))",
        # A stage chosen before the key changes is saved under the new one
        "view = saved || { stage: view.stage, open: [] };\n          save();",
        'new EventSource("/events")',
        # Confetti, once
        'state.status !== "delivered" || localStorage.getItem(done)',
        ">PR</a>",
    ],
)
def test_the_page_has(part: str) -> None:
    assert part in PAGE.read_text()


def test_the_port_of_the_dashboard() -> None:
    assert PORT == 8001
