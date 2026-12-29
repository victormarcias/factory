"""The history of each run, and the facts that the program prints."""

import json
import sqlite3
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypedDict, cast
from uuid import uuid4

type Stage = Literal["Spec", "Worker", "Checks", "Reviewer", "Ready for Approval"]

# Goes up when the content of a log changes its shape
LOG_VERSION = 1

STAGES: dict[str, Stage] = {
    # The run exists, and no node has started
    "__start__": "Spec",
    "analyst": "Spec",
    "approve_spec": "Spec",
    "prepare": "Worker",
    "baseline": "Checks",
    "ask_tests": "Checks",
    "next_iteration": "Worker",
    "worker": "Worker",
    "ask_user": "Worker",
    "check": "Checks",
    "reviewer": "Reviewer",
    "deliver": "Reviewer",
    "await_review": "Reviewer",
    "classify": "Reviewer",
    "apply_review": "Reviewer",
    "push_fix": "Reviewer",
    "answer_fixes": "Reviewer",
    "unresolved": "Reviewer",
    "abandon": "Reviewer",
}


def stage_of(node: str) -> Stage:
    """Every other node leaves the run to the user."""
    return STAGES.get(node, "Ready for Approval")


class Section(TypedDict):
    label: str
    text: str


class Step(TypedDict):
    id: int
    time: float
    stage: Stage
    title: str
    detail: list[Section]
    # The pull request, on the steps that know it
    url: str
    # The iteration of the flow. 0 before the first one, or when unknown
    iteration: int


def sections(**texts: str) -> list[Section]:
    """One section for each text that is not empty, labelled after its name."""
    return [
        {"label": name.replace("_", " ").capitalize(), "text": text}
        for name, text in texts.items()
        if text.strip()
    ]


def print_fact(fact: Mapping[str, object]) -> None:
    print(json.dumps(fact, ensure_ascii=False), flush=True)


@dataclass(frozen=True)
class Journal:
    """A table of steps. Each call has its own connection, so any thread works."""

    path: Path
    emit: Callable[[Mapping[str, object]], None] = print_fact

    @contextmanager
    def database(self) -> Generator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS steps "
                "(id INTEGER PRIMARY KEY AUTOINCREMENT, ticket TEXT, step TEXT)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS runs (ticket TEXT PRIMARY KEY, id TEXT)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS logs "
                "(ticket TEXT, run TEXT, PRIMARY KEY (ticket, run))"
            )
            yield connection

    def add(
        self,
        ticket: str,
        stage: Stage,
        title: str,
        detail: list[Section] | None = None,
        url: str = "",
        *,
        iteration: int = 0,
    ) -> None:
        step = {
            "time": time.time(),
            "stage": stage,
            "title": title,
            "detail": detail or [],
            "url": url,
            "iteration": iteration,
        }
        with self.database() as database:
            database.execute(
                "INSERT INTO steps (ticket, step) VALUES (?, ?)",
                (ticket, json.dumps(step, ensure_ascii=False)),
            )

    def fact(self, ticket: str, name: str, **values: object) -> None:
        self.emit({"fact": name, "ticket": ticket, **values})

    def steps(self, ticket: str) -> list[Step]:
        with self.database() as database:
            rows = cast(
                list[tuple[int, str]],
                database.execute(
                    "SELECT id, step FROM steps WHERE ticket = ? ORDER BY id",
                    (ticket,),
                ).fetchall(),
            )
        return [
            cast(Step, {"iteration": 0, **json.loads(step), "id": number})
            for number, step in rows
        ]

    def begin(self, ticket: str) -> None:
        """Empties the history of the ticket and gives its new run an id."""
        with self.database() as database:
            database.execute("DELETE FROM steps WHERE ticket = ?", (ticket,))
            database.execute(
                "INSERT OR REPLACE INTO runs (ticket, id) VALUES (?, ?)",
                (ticket, uuid4().hex),
            )

    def run_id(self, ticket: str) -> str:
        with self.database() as database:
            row = cast(
                tuple[str] | None,
                database.execute(
                    "SELECT id FROM runs WHERE ticket = ?", (ticket,)
                ).fetchone(),
            )
        return row[0] if row else ""

    def keep_log(self, ticket: str, state: Mapping[str, object]) -> None:
        """Writes the log of the current run next to the history, only once.

        A log that is still there belongs to an earlier run: it is renamed.
        """
        run = (ticket, self.run_id(ticket))
        with self.database() as database:
            query = "SELECT 1 FROM logs WHERE ticket = ? AND run = ?"
            if database.execute(query, run).fetchone():
                return
            path = self.path.parent / f"{ticket}-factory-log.json"
            if path.exists():
                number = 2
                while (
                    kept := path.with_name(f"{ticket}-{number}-factory-log.json")
                ).exists():
                    number += 1
                path.rename(kept)
            log = {**state, "version": LOG_VERSION}
            path.write_text(json.dumps(log, ensure_ascii=False))
            database.execute("INSERT INTO logs (ticket, run) VALUES (?, ?)", run)
