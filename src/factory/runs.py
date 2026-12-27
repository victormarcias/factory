"""Starts, resumes and reports runs. One run per ticket."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command, StateSnapshot

from factory.errors import FactoryError
from factory.git import Repo
from factory.graph import Factory, Graph, find_repo
from factory.models import State

TICKET = re.compile(r"[A-Za-z][A-Za-z0-9]*-\d+")
# Node visits, far above what the rounds of one call can use
RECURSION_LIMIT = 1000


class Pending(TypedDict):
    id: int


class Waiting(TypedDict):
    """What an interrupted run shows. The rest depends on what it waits for."""

    actions: list[str]
    findings: NotRequired[list[Pending]]


@dataclass(frozen=True)
class Runs:
    factory: Factory
    checkpointer: BaseCheckpointSaver[str]

    @property
    def graph(self) -> Graph:
        return self.factory.build(self.checkpointer)

    def config(self, ticket: str) -> RunnableConfig:
        if not TICKET.fullmatch(ticket):
            raise FactoryError(f"{ticket} is not a ticket id.")
        return {
            "configurable": {"thread_id": ticket.upper()},
            "recursion_limit": RECURSION_LIMIT,
        }

    def snapshot(self, ticket: str) -> StateSnapshot:
        return self.graph.get_state(self.config(ticket))

    def start(self, ticket: str, request: str, repo: str | None) -> dict[str, object]:
        config, snapshot = self.config(ticket), self.snapshot(ticket)
        if snapshot.next:
            raise FactoryError(f"{ticket} already has a run. Resume it.")
        if not request.strip():
            raise FactoryError("The ticket is empty.")
        name = repo or self.factory.settings.prototypes_repo
        Repo(find_repo(self.factory.root, name)).require_ready()
        self.checkpointer.delete_thread(ticket.upper())
        first = State(
            ticket=ticket.upper(),
            request=request,
            requested_repo=repo,
        )
        self.graph.invoke(first, config)
        return self.report(ticket)

    def resume(
        self,
        ticket: str,
        action: str,
        note: str,
        rounds: int,
        accept: Sequence[int] = (),
        reject: Sequence[int] = (),
    ) -> dict[str, object]:
        config, snapshot = self.config(ticket), self.snapshot(ticket)
        if action == "abandon" and snapshot.next and not snapshot.interrupts:
            # A stopped run leaves as if the user had abandoned the spec
            self.graph.update_state(
                config, {"decision": "abandon"}, as_node="approve_spec"
            )
            self.graph.invoke(None, config)
            return self.report(ticket)
        waiting = self.waiting(snapshot)
        if waiting is None:
            raise FactoryError(f"{ticket} is not waiting for an answer.")
        if action not in waiting["actions"]:
            raise FactoryError(
                f"{action} is not valid now. Use: {', '.join(waiting['actions'])}."
            )
        if action in {"revise", "respec"} and not note.strip():
            raise FactoryError(f"{action} needs a note with what to change.")
        if rounds < 1:
            raise FactoryError("The number of rounds must be positive.")
        if action == "decide":
            pending = sorted(f["id"] for f in waiting.get("findings", []))
            if sorted([*accept, *reject]) != pending:
                raise FactoryError(
                    f"Accept or reject each of these findings once: {pending}."
                )
        answer = {
            "action": action,
            "note": note,
            "rounds": rounds,
            "accept": list(accept),
        }
        self.graph.invoke(Command(resume=answer), config)
        return self.report(ticket)

    def retry(self, ticket: str) -> dict[str, object]:
        snapshot = self.snapshot(ticket)
        if not snapshot.next or self.waiting(snapshot):
            raise FactoryError(f"{ticket} has no failed step.")
        self.graph.invoke(None, self.config(ticket))
        return self.report(ticket)

    def report(self, ticket: str) -> dict[str, object]:
        snapshot = self.snapshot(ticket)
        if not snapshot.values:
            raise FactoryError(f"{ticket} has no run.")
        state = State.model_validate(snapshot.values)
        report: dict[str, object] = {
            "ticket": state.ticket,
            "rounds": state.rounds,
            "list_price_usd": round(state.cost_usd, 2),
        }
        if waiting := self.waiting(snapshot):
            return {**report, "status": "waiting", **waiting}
        if snapshot.next:
            return {**report, "status": "stopped", "step": snapshot.next[0]}
        return {
            **report,
            "status": state.outcome,
            "repo": Path(state.repo).name,
            "branch": state.branch,
            "pr_url": state.pr_url,
        }

    @staticmethod
    def waiting(snapshot: StateSnapshot) -> Waiting | None:
        if not snapshot.interrupts:
            return None
        return cast(Waiting, snapshot.interrupts[0].value)
