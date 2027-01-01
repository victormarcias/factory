"""Command line. stdout has a JSON line for each fact and a last one with the
result; the progress goes to stderr."""

import argparse
import fcntl
import json
import sqlite3
import sys
import webbrowser
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import TextIO

from langgraph.checkpoint.sqlite import SqliteSaver

from factory.agent import CliAgent
from factory.dashboard import PORT, answer_spec, last_state, page_with, serve_run
from factory.errors import Busy, FactoryError
from factory.graph import Factory, log
from factory.journal import Journal
from factory.runs import Runs, Work
from factory.settings import ROOT, load_settings, projects_root


def parser() -> argparse.ArgumentParser:
    main = argparse.ArgumentParser(prog="factory", description=__doc__)
    commands = main.add_subparsers(dest="command", required=True)

    start = commands.add_parser("start", help="run a ticket from its spec on")
    start.add_argument("ticket")
    start.add_argument("--repo", help="repo to change; none means a prototype")
    start.add_argument(
        "--file", type=Path, help="text of the ticket; standard input by default"
    )
    start.add_argument(
        "--review-effort",
        choices=["high"],
        default="",
        help="effort of the Code Review; the usual one by default",
    )

    resume = commands.add_parser("resume", help="answer a run that is waiting")
    resume.add_argument("ticket")
    resume.add_argument(
        "action",
        choices=["approve", "revise", "continue", "abandon"],
    )
    resume.add_argument(
        "--note", default="", help="what to change in the spec, or to tell the worker"
    )

    show = commands.add_parser("log", help="open the page of a past run")
    show.add_argument("ticket")
    show.add_argument(
        "--file", type=Path, help="log of the run; the local history by default"
    )

    for name, text in (
        ("retry", "repeat the step that failed"),
        ("status", "show where a run is"),
    ):
        commands.add_parser(name, help=text).add_argument("ticket")
    return main


@contextmanager
def single_run(folder: Path) -> Generator[TextIO]:
    """Yields the lock file, where the run that holds it says where it is."""
    with (folder / "lock").open("a+") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            file.seek(0)
            raise Busy(file.read().strip()) from error
        file.truncate(0)
        try:
            yield file
        finally:
            file.truncate(0)


def execute(
    options: argparse.Namespace, data: Path = ROOT / "data", port: int = PORT
) -> dict[str, object]:
    try:
        return execute_here(options, data, port)
    except Busy as busy:
        if options.command != "resume" or not busy.url:
            raise
        return answer_spec(busy.url, options.ticket, options.action, options.note)


def execute_here(
    options: argparse.Namespace, data: Path, port: int
) -> dict[str, object]:
    settings = load_settings()
    data.mkdir(exist_ok=True)
    path = data / "runs.sqlite"
    agent = CliAgent(settings.agent_timeout_minutes * 60)
    factory = Factory(settings, projects_root(), agent, Journal(path))
    with closing(sqlite3.connect(path, check_same_thread=False)) as connection:
        runs = Runs(factory, SqliteSaver(connection))
        if options.command == "status":
            return runs.report(options.ticket)
        if options.command == "log":
            return show_log(runs, options.ticket, options.file, data)
        with single_run(data) as lock:

            def prepare() -> Work:
                match options.command:
                    case "start":
                        file: Path | None = options.file
                        text = file.read_text() if file else sys.stdin.read()
                        return runs.new_run(
                            options.ticket,
                            text,
                            options.repo,
                            options.review_effort,
                        )
                    case "resume":
                        return runs.answer(options.ticket, options.action, options.note)
                    case _:
                        return runs.failed_step(options.ticket)

            def announce(url: str) -> None:
                lock.write(url)
                lock.flush()
                log(f"Dashboard: {url}")
                webbrowser.open(url)

            return serve_run(runs, options.ticket, prepare, announce, port)


def show_log(
    runs: Runs, ticket: str, file: Path | None, data: Path
) -> dict[str, object]:
    """Opens the page of a run from its log, or from the local history."""
    try:
        state = json.loads(file.read_text()) if file else last_state(runs, ticket)
    except ValueError as error:
        raise FactoryError(f"{file} is not a log: {error}") from error
    page = data.resolve() / f"{ticket.upper()}.html"
    page.write_text(page_with(state))
    webbrowser.open(page.as_uri())
    return {"ticket": ticket.upper(), "status": "shown", "page": str(page)}


def main() -> None:
    try:
        result = execute(parser().parse_args())
    except (FactoryError, OSError) as error:
        print(json.dumps({"status": "error", "message": str(error)}))
        sys.exit(1)
    print(json.dumps(result, ensure_ascii=False))
