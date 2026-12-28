"""The local page of a run: it shows the steps and takes the answers."""

import json
import queue
import re
import socket
import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import closing, contextmanager
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, TypedDict, cast
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, ValidationError

from factory.errors import Busy, FactoryError
from factory.journal import stage_of
from factory.models import Spec
from factory.runs import Runs, Work
from factory.settings import ROOT

HOST = "127.0.0.1"
# The name of the loopback interface in the address of the page
NAME = "localhost"
PORT = 8001
PAGE = Path(__file__).with_name("page.html")
ICON = ROOT / "favicon.png"
# Seconds between two looks at the history
POLL_SECONDS = 0.5
# Seconds that the open pages have to receive the final state
CLOSE_TIMEOUT = 5
# Seconds that the command line waits for the page of the run
ANSWER_TIMEOUT = 10
BODY_LIMIT = 100_000


class Choice(TypedDict):
    action: str
    label: str
    effect: str


class Pause(TypedDict):
    """A question for the user, with its context."""

    id: int
    kind: str
    happened: str
    changes: str
    actions: list[Choice]
    # Whether the answer can carry a text for the worker
    note: bool


class Reply(BaseModel):
    """What the page sends to answer a pause."""

    model_config = ConfigDict(extra="forbid")

    pause: int
    action: str
    note: str = ""


class Refused(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


def choice(action: str, label: str, effect: str) -> Choice:
    return {"action": action, "label": label, "effect": effect}


def pr_link(url: str) -> str:
    """The pull request in the review tool."""
    parts = urlsplit(url)
    if parts.netloc != "github.com":
        return url
    return urlunsplit(parts._replace(netloc="linear.review"))


def first_sentence(text: str) -> str:
    """The text in its shortest form, for the header of the page."""
    return re.split(r"(?<=[.!?])\s", " ".join(text.split()), maxsplit=1)[0]


def pause_view(runs: Runs, ticket: str, number: int, error: str) -> Pause:
    snapshot = runs.snapshot(ticket)
    waiting = runs.waiting(snapshot)
    abandon = choice(
        "abandon",
        "Abandon",
        "Ends the run. Unfinished work goes to a Git stash, and an open pull "
        "request stays open.",
    )
    changes = "The run is paused, and the work stays where it is."
    if waiting is None:
        return {
            "id": number,
            "kind": "stopped",
            "happened": f"The step `{snapshot.next[0]}` failed: {error}",
            "changes": changes,
            "actions": [choice("retry", "Retry", "Runs the step again."), abandon],
            "note": False,
        }
    if waiting["waiting_for"] == "spec":
        return {
            "id": number,
            "kind": "spec",
            "happened": "The analyst wrote the spec.",
            "changes": "Nothing in the repo changes until the spec is approved. "
            "Approve it or ask for changes in the chat.",
            "actions": [],
            "note": False,
        }
    return {
        "id": number,
        "kind": "blocked",
        "happened": f"The worker is blocked: {waiting.get('reason', '')}",
        "changes": changes,
        "actions": [
            choice(
                "continue", "Continue", "The worker goes on, and reads your answer."
            ),
            abandon,
        ],
        "note": True,
    }


class Board:
    """What the server threads and the run share."""

    def __init__(self, runs: Runs, ticket: str) -> None:
        self.runs = runs
        self.ticket = ticket
        self.replies: queue.Queue[Work] = queue.Queue()
        # Set once the run of the page exists
        self.ready = threading.Event()
        self.closed = threading.Event()
        self.lock = threading.Condition()
        self.status = "running"
        self.reason = ""
        self.pause: Pause | None = None
        self.pauses = 0
        self.streams = 0

    def wait_for_answer(self, error: str) -> Work:
        pause = pause_view(self.runs, self.ticket, self.pauses + 1, error)
        with self.lock:
            self.pauses += 1
            self.pause = pause
            self.status = "stopped" if pause["kind"] == "stopped" else "waiting"
        waiting = self.runs.waiting(self.runs.snapshot(self.ticket))
        if waiting and "spec" in waiting:
            # Printed once the answer can arrive
            self.runs.journal.fact(
                self.ticket.upper(),
                "spec_written",
                repo=waiting["repo"],
                spec=waiting["spec"],
            )
        return self.replies.get()

    def submit(self, reply: Reply) -> None:
        with self.lock:
            pause = self.pause
            if pause is None or reply.pause != pause["id"]:
                raise Refused(HTTPStatus.CONFLICT, "That question is not open.")
            try:
                work = self.runs.answer(self.ticket, reply.action, reply.note)
            except FactoryError as error:
                raise Refused(HTTPStatus.BAD_REQUEST, str(error)) from error
            self.pause, self.status = None, "running"
            self.replies.put(work)

    def end(self, report: Mapping[str, object]) -> None:
        with self.lock:
            self.status = str(report["status"])
            self.reason = str(report.get("reason", ""))
            self.pause = None
        self.closed.set()

    def view(self) -> dict[str, object]:
        ticket = self.ticket.upper()
        with self.lock:
            status, reason, pause = self.status, self.reason, self.pause
        steps = self.runs.journal.steps(ticket)
        urls = [step["url"] for step in steps if step["url"]]
        snapshot = self.runs.snapshot(ticket)
        values = snapshot.values.get("spec")
        spec = Spec.model_validate(values) if values else None
        template = self.runs.factory.settings.ticket_url
        return {
            "ticket": ticket,
            "ticket_link": template.replace("{ticket}", ticket),
            "title": spec.title if spec else "",
            "summary": first_sentence(spec.summary) if spec else "",
            "run": self.runs.journal.run_id(ticket),
            "status": status,
            # Where the run is now. Empty when it ended
            "stage": stage_of(snapshot.next[0]) if snapshot.next else "",
            "ended": status not in {"running", "waiting", "stopped"},
            "reason": reason,
            "iteration": snapshot.values.get("iteration", 0),
            "limit": snapshot.values.get("limit", 0),
            "pr_link": pr_link(urls[-1]) if urls else "",
            "steps": steps,
            "pause": pause,
        }

    @contextmanager
    def stream(self) -> Generator[None]:
        with self.lock:
            self.streams += 1
        try:
            yield
        finally:
            with self.lock:
                self.streams -= 1
                self.lock.notify_all()

    def drain(self) -> None:
        """Waits for the open pages to receive the last state."""
        self.closed.set()
        self.ready.set()
        with self.lock:
            self.lock.wait_for(lambda: self.streams == 0, CLOSE_TIMEOUT)


def last_state(runs: Runs, ticket: str) -> dict[str, object]:
    """What the page of a run shows when nothing serves it."""
    board = Board(runs, ticket)
    board.end(runs.report(ticket))
    return board.view()


def page_with(state: Mapping[str, object]) -> str:
    """The page with the state of a run inside, which needs no server."""
    # No text of the run can close the script
    data = json.dumps(state).replace("<", "\\u003c")
    return PAGE.read_text().replace("<script>", f"<script>window.LOG = {data};", 1)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, board: Board) -> None:
        super().__init__((HOST, port), Handler)
        self.board = board

    @property
    def origin(self) -> str:
        return f"http://{NAME}:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        """The progress of the run is the only output."""

    @property
    def app(self) -> Server:
        return cast(Server, self.server)

    def do_GET(self) -> None:
        try:
            self.check_host()
            if self.path == "/":
                self.send(HTTPStatus.OK, "text/html", PAGE.read_bytes())
            elif self.path == "/favicon.png":
                self.send(HTTPStatus.OK, "image/png", ICON.read_bytes())
            elif self.path == "/events":
                self.send_events()
            else:
                raise Refused(HTTPStatus.NOT_FOUND, "There is nothing here.")
        except Refused as error:
            self.send_refusal(error)

    def do_POST(self) -> None:
        try:
            self.check_host()
            if self.headers.get("Origin") != self.app.origin:
                raise Refused(HTTPStatus.FORBIDDEN, "Answer from the page of the run.")
            if self.path != "/answer":
                raise Refused(HTTPStatus.NOT_FOUND, "There is nothing here.")
            self.app.board.submit(self.read_reply())
            self.send(HTTPStatus.OK, "application/json", b"{}")
        except Refused as error:
            self.send_refusal(error)

    def check_host(self) -> None:
        if self.headers.get("Host") != f"{NAME}:{self.app.server_port}":
            raise Refused(HTTPStatus.FORBIDDEN, "Unknown host.")

    def read_reply(self) -> Reply:
        try:
            length = int(self.headers.get("Content-Length", ""))
            if not 0 <= length <= BODY_LIMIT:
                raise ValueError
            return Reply.model_validate_json(self.rfile.read(length))
        except (ValueError, ValidationError) as error:
            raise Refused(HTTPStatus.BAD_REQUEST, "Unreadable answer.") from error

    def send(self, status: HTTPStatus, kind: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_refusal(self, error: Refused) -> None:
        body = json.dumps({"message": str(error)}).encode()
        self.send(error.status, "application/json", body)

    def send_events(self) -> None:
        """Sends the state each time it changes, until the run ends."""
        board = self.app.board
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        sent = ""
        with board.stream():
            board.ready.wait()
            try:
                while True:
                    # Read before the view, so the last one is never missed
                    closed = board.closed.is_set()
                    state = json.dumps(board.view())
                    # An empty comment finds out that the page is gone
                    message = f"data: {state}\n\n" if state != sent else ":\n\n"
                    self.wfile.write(message.encode())
                    self.wfile.flush()
                    sent = state
                    if closed:
                        return
                    board.closed.wait(POLL_SECONDS)
            except ConnectionError:
                return


def listening(port: int) -> bool:
    try:
        with socket.create_connection((NAME, port), timeout=1):
            return True
    except OSError:
        return False


@contextmanager
def serving(board: Board, port: int) -> Generator[Server]:
    """Port 0 takes any free one."""
    busy = f"Port {port} is busy. Stop the program that uses it."
    # A listener on every interface would not stop the bind
    if port and listening(port):
        raise FactoryError(busy)
    try:
        server = Server(port, board)
    except OSError as error:
        raise FactoryError(f"{busy} ({error})") from error
    thread = threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True)
    thread.start()
    try:
        yield server
    finally:
        board.drain()
        server.shutdown()
        server.server_close()


def serve_run(
    runs: Runs,
    ticket: str,
    prepare: Callable[[], Work],
    announce: Callable[[str], None],
    port: int = PORT,
) -> dict[str, object]:
    """Serves the page while the run goes from one answer to the next."""
    board = Board(runs, ticket)
    with serving(board, port) as server:
        work = prepare()
        board.ready.set()
        announce(server.origin)
        while True:
            error = ""
            try:
                work()
            except Exception as failure:
                if not runs.snapshot(ticket).next:
                    raise
                error = str(failure) or type(failure).__name__
            if not runs.snapshot(ticket).next:
                report = runs.report(ticket)
                board.end(report)
                return report
            work = board.wait_for_answer(error)


def answer_spec(url: str, ticket: str, action: str, note: str) -> dict[str, object]:
    """Sends an answer to the spec to the process that serves the run."""
    address = urlsplit(url).netloc
    try:
        with closing(HTTPConnection(address, timeout=ANSWER_TIMEOUT)) as events:
            events.request("GET", "/events")
            line = events.getresponse().readline()
        state = cast(dict[str, Any], json.loads(line.removeprefix(b"data: ")))
        pause = cast(Pause | None, state["pause"])
        if state["ticket"] != ticket.upper() or not pause or pause["kind"] != "spec":
            raise Busy(url)
        body = json.dumps({"pause": pause["id"], "action": action, "note": note})
        with closing(HTTPConnection(address, timeout=ANSWER_TIMEOUT)) as answer:
            answer.request("POST", "/answer", body, {"Origin": url})
            response = answer.getresponse()
            reply = cast(dict[str, str], json.loads(response.read()))
    except (OSError, HTTPException, ValueError) as error:
        raise FactoryError(f"The run at {url} does not answer: {error}") from error
    if response.status != HTTPStatus.OK:
        raise FactoryError(reply["message"])
    return {"ticket": ticket.upper(), "status": "sent", "action": action, "url": url}
