"""Command line. stdout has a JSON line for each fact and a last one with the
result; the progress goes to stderr."""

import argparse
import fcntl
import json
import sqlite3
import sys
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import TextIO

from langgraph.checkpoint.sqlite import SqliteSaver

from factory.agent import CliAgent
from factory.dashboard import PORT, busy_message, serve_run
from factory.errors import FactoryError
from factory.graph import Factory, log
from factory.journal import Journal
from factory.runs import Runs, Work
from factory.settings import ROOT, load_settings, projects_root


def parser() -> argparse.ArgumentParser:
    main = argparse.ArgumentParser(prog="factory", description=__doc__)
    commands = main.add_subparsers(dest="command", required=True)

    start = commands.add_parser("start", help="write the spec of a ticket")
    start.add_argument("ticket")
    start.add_argument("--repo", help="repo to change; none means a prototype")
    start.add_argument(
        "--file", type=Path, help="text of the ticket; standard input by default"
    )

    resume = commands.add_parser("resume", help="answer a run that is waiting")
    resume.add_argument("ticket")
    resume.add_argument(
        "action",
        choices=["approve", "revise", "decide", "abandon"],
    )
    resume.add_argument("--note", default="", help="what to change in the spec")
    for name, text in (("--accept", "findings to fix"), ("--reject", "to leave")):
        resume.add_argument(name, type=int, nargs="+", default=[], help=text)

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
            raise FactoryError(busy_message(file.read().strip())) from error
        file.truncate(0)
        try:
            yield file
        finally:
            file.truncate(0)


def run_alone(runs: Runs, ticket: str, work: Work) -> dict[str, object]:
    """Carries out an answer that leaves the run at its spec, with no page."""
    try:
        work()
    except Exception as failure:
        if not runs.snapshot(ticket).next:
            raise
        reason = str(failure) or type(failure).__name__
        return {**runs.report(ticket), "reason": reason}
    return runs.report(ticket)


def execute(
    options: argparse.Namespace, data: Path = ROOT / "data", port: int = PORT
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
        with single_run(data) as lock:

            def prepare() -> Work:
                match options.command:
                    case "start":
                        file: Path | None = options.file
                        text = file.read_text() if file else sys.stdin.read()
                        return runs.new_run(options.ticket, text, options.repo)
                    case "resume":
                        return runs.answer(
                            options.ticket,
                            options.action,
                            options.note,
                            options.accept,
                            options.reject,
                        )
                    case _:
                        return runs.failed_step(options.ticket)

            def announce(url: str) -> None:
                lock.write(url)
                lock.flush()
                log(f"Dashboard: {url}")

            action = "retry" if options.command == "retry" else None
            if options.command == "resume":
                action = options.action
            if not (action and runs.needs_page(options.ticket, action)):
                return run_alone(runs, options.ticket, prepare())
            return serve_run(runs, options.ticket, prepare, announce, port)


def main() -> None:
    try:
        result = execute(parser().parse_args())
    except (FactoryError, OSError) as error:
        print(json.dumps({"status": "error", "message": str(error)}))
        sys.exit(1)
    print(json.dumps(result, ensure_ascii=False))
