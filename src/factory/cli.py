"""Command line. Prints one JSON object; the progress goes to stderr."""

import argparse
import fcntl
import json
import sqlite3
import sys
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

from factory.agent import CliAgent
from factory.errors import FactoryError
from factory.graph import Factory
from factory.runs import Runs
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
        choices=["approve", "revise", "more", "respec", "decide", "abandon"],
    )
    resume.add_argument("--note", default="", help="what to change in the spec")
    resume.add_argument("--rounds", type=int, default=1, help="rounds to add")
    for name, text in (("--accept", "findings to fix"), ("--reject", "to leave")):
        resume.add_argument(name, type=int, nargs="+", default=[], help=text)

    for name, text in (
        ("retry", "repeat the step that failed"),
        ("status", "show where a run is"),
    ):
        commands.add_parser(name, help=text).add_argument("ticket")
    return main


@contextmanager
def single_run(folder: Path) -> Generator[None]:
    with (folder / "lock").open("w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise FactoryError("Another run is working. Wait for it.") from error
        yield


def execute(options: argparse.Namespace) -> dict[str, object]:
    settings = load_settings()
    data = ROOT / "data"
    data.mkdir(exist_ok=True)
    agent = CliAgent(settings.agent_timeout_minutes * 60)
    factory = Factory(settings, projects_root(), agent)
    path = data / "runs.sqlite"
    with closing(sqlite3.connect(path, check_same_thread=False)) as connection:
        runs = Runs(factory, SqliteSaver(connection))
        if options.command == "status":
            return runs.report(options.ticket)
        with single_run(data):
            match options.command:
                case "start":
                    file: Path | None = options.file
                    text = file.read_text() if file else sys.stdin.read()
                    return runs.start(options.ticket, text, options.repo)
                case "resume":
                    return runs.resume(
                        options.ticket,
                        options.action,
                        options.note,
                        options.rounds,
                        options.accept,
                        options.reject,
                    )
                case _:
                    return runs.retry(options.ticket)


def main() -> None:
    try:
        result = execute(parser().parse_args())
    except (FactoryError, OSError) as error:
        print(json.dumps({"status": "error", "message": str(error)}))
        sys.exit(1)
    print(json.dumps(result, ensure_ascii=False, indent=2))
