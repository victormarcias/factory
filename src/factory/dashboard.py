"""The local page of a run: it shows the steps and takes the answers."""

import json
import mimetypes
import queue
import socket
import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TypedDict, cast
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from factory.errors import FactoryError
from factory.graph import spec_sections
from factory.journal import Section
from factory.models import Finding, Question, Spec
from factory.runs import Runs, Work

HOST = "127.0.0.1"
PORT = 8001
PAGE = Path(__file__).with_name("page.html")
# Seconds between two looks at the history
POLL_SECONDS = 0.5
# Seconds that the open pages have to receive the final state
CLOSE_TIMEOUT = 5
BODY_LIMIT = 100_000


class Choice(TypedDict):
    action: str
    label: str
    effect: str


class FindingChoice(TypedDict):
    id: int
    text: str
    happened: str
    fix: str
    leave: str


class Image(TypedDict):
    label: str
    url: str


# The screenshots of a pause, in the order the page shows them
IMAGE_LABELS = {"after": "After", "before": "Before", "reference": "Ticket image"}


class Pause(TypedDict):
    """A question for the user, with its context."""

    id: int
    kind: str
    happened: str
    changes: str
    actions: list[Choice]
    sections: list[Section]
    questions: list[dict[str, object]]
    findings: list[FindingChoice]
    images: list[Image]


class Reply(BaseModel):
    """What the page sends to answer a pause."""

    model_config = ConfigDict(extra="forbid")

    pause: int
    action: str
    note: str = ""
    # The option chosen for each question, both by position
    answers: dict[int, int] = Field(default_factory=dict[int, int])
    accept: list[int] = Field(default_factory=list[int])
    reject: list[int] = Field(default_factory=list[int])


class Refused(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


def choice(action: str, label: str, effect: str) -> Choice:
    return {"action": action, "label": label, "effect": effect}


def busy_message(url: str) -> str:
    if url:
        return f"Another run is working. Follow it and answer it at {url}"
    return "Another run is working. Wait for it."


def pr_link(url: str) -> str:
    """The pull request in the review tool."""
    parts = urlsplit(url)
    if parts.netloc != "github.com":
        return url
    return urlunsplit(parts._replace(netloc="linear.review"))


def finding_choice(data: dict[str, object]) -> FindingChoice:
    finding = Finding.model_validate(data)
    facts = [f"The review left a finding with score {finding.score}/10."]
    if finding.about_security:
        facts.append("It is about security.")
    fix = "The worker fixes it, and the fix is pushed to the pull request."
    if finding.changes_spec:
        facts.append("Fixing it changes the approved spec.")
        fix += " It is added to the criteria."
    return {
        "id": finding.id,
        "text": finding.text,
        "happened": " ".join(facts),
        "fix": fix,
        "leave": "It is noted on the pull request, and nothing changes.",
    }


def pause_view(runs: Runs, ticket: str, number: int, error: str) -> Pause:
    snapshot = runs.snapshot(ticket)
    waiting = cast(dict[str, object] | None, runs.waiting(snapshot))
    pause: Pause = {
        "id": number,
        "kind": "stopped",
        "happened": f"The step `{snapshot.next[0]}` failed: {error}",
        "changes": "The run is paused, and the work stays where it is.",
        "actions": [
            choice("retry", "Retry", "Runs the step again."),
            choice(
                "abandon",
                "Abandon",
                "Ends the run. Unfinished work goes to a Git stash, and an open "
                "pull request stays open.",
            ),
        ],
        "sections": [],
        "questions": [],
        "findings": [],
        "images": [],
    }
    if waiting is None:
        return pause
    state = runs.state(ticket)
    if waiting["waiting_for"] == "spec" and state.spec:
        questions: list[Question] = state.spec.questions
        pause.update(
            kind="spec",
            happened="The PO wrote the spec.",
            changes="Nothing in the repo changes until the spec is approved.",
            actions=[
                choice(
                    "approve", "Approve", "Creates the branch and starts the worker."
                ),
                choice(
                    "revise",
                    "Revise",
                    "Sends the chosen options and the note to the PO, which "
                    "writes the spec again.",
                ),
                choice("abandon", "Abandon", "Ends the run. The repo stays as it is."),
            ],
            sections=spec_sections(state.spec, state.repo),
            questions=[q.model_dump() for q in questions],
        )
        return pause
    if waiting["waiting_for"] == "screen":
        shown = cast(dict[str, str], waiting["images"])
        pause.update(
            kind="screen",
            happened="QA approved the change. Check its screenshot.",
            changes="Nothing is committed or pushed until the screenshot is approved.",
            actions=[
                choice("approve", "Approve", "Commits and pushes the change."),
                choice(
                    "revise",
                    "Ask for changes",
                    "Sends the note to the worker for one more round.",
                ),
                choice(
                    "abandon",
                    "Abandon",
                    "Ends the run. Unfinished work goes to a Git stash, and an open "
                    "pull request stays open.",
                ),
            ],
            images=[
                {"label": label, "url": f"/images/{number}/{name}"}
                for name, label in IMAGE_LABELS.items()
                if name in shown
            ],
        )
        return pause
    findings = cast(list[dict[str, object]], waiting["findings"])
    pause.update(
        kind="review",
        happened="The review of the pull request left findings to decide.",
        changes="The findings to fix go back to the worker. The rest are noted "
        "on the pull request.",
        actions=[
            choice("decide", "Send decision", "Applies the choice of each finding."),
            choice("abandon", "Abandon", "Ends the run. The pull request stays open."),
        ],
        findings=[finding_choice(f) for f in findings],
    )
    return pause


def revision_note(pause: Pause, reply: Reply) -> str:
    """The chosen options and the free text, as one note for the PO."""
    lines: list[str] = []
    for number, option in sorted(reply.answers.items()):
        try:
            if number < 0 or option < 0:
                raise IndexError
            question = Question.model_validate(pause["questions"][number])
            lines.append(f"{question.question}\n{question.options[option].answer}")
        except IndexError as error:
            raise Refused(HTTPStatus.BAD_REQUEST, "Unknown option.") from error
    return "\n\n".join([*lines, *([reply.note.strip()] if reply.note.strip() else [])])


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
        return self.replies.get()

    def image(self, url: str) -> Path:
        """An image of the open pause. Nothing else is read from the disk."""
        missing = Refused(HTTPStatus.NOT_FOUND, "There is nothing here.")
        with self.lock:
            shown = [i["url"] for i in self.pause["images"]] if self.pause else []
        if url not in shown:
            raise missing
        waiting = cast(
            dict[str, object], self.runs.waiting(self.runs.snapshot(self.ticket))
        )
        images = cast(dict[str, str], waiting["images"])
        path = Path(images[url.rsplit("/", 1)[-1]])
        folder = self.runs.journal.folder(self.ticket.upper())
        if not path.resolve().is_relative_to(folder) or not path.is_file():
            raise missing
        return path

    def submit(self, reply: Reply) -> None:
        with self.lock:
            pause = self.pause
            if pause is None or reply.pause != pause["id"]:
                raise Refused(HTTPStatus.CONFLICT, "That question is not open.")
            revise = reply.action == "revise"
            note = revision_note(pause, reply) if revise else reply.note
            try:
                work = self.runs.answer(
                    self.ticket, reply.action, note, reply.accept, reply.reject
                )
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
        spec = self.runs.snapshot(ticket).values.get("spec")
        template = self.runs.factory.settings.ticket_url
        return {
            "ticket": ticket,
            "ticket_link": template.replace("{ticket}", ticket),
            "title": Spec.model_validate(spec).title if spec else "",
            "run": self.runs.journal.run_id(ticket),
            "status": status,
            "ended": status not in {"running", "waiting", "stopped"},
            "reason": reason,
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


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, board: Board) -> None:
        super().__init__((HOST, port), Handler)
        self.board = board

    @property
    def origin(self) -> str:
        return f"http://{HOST}:{self.server_port}"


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
            elif self.path == "/events":
                self.send_events()
            elif self.path.startswith("/images/"):
                image = self.app.board.image(self.path)
                kind = mimetypes.guess_type(image.name)[0] or "image/png"
                self.send(HTTPStatus.OK, kind, image.read_bytes())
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
        if self.headers.get("Host") != f"{HOST}:{self.app.server_port}":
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
        charset = "" if kind.startswith("image/") else "; charset=utf-8"
        self.send_header("Content-Type", kind + charset)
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
        with socket.create_connection((HOST, port), timeout=1):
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
        announce(server.origin)
        work = prepare()
        board.ready.set()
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
