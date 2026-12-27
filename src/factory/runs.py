"""Starts, resumes and reports runs. One run per ticket."""

import re
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command, StateSnapshot

from factory.errors import FactoryError
from factory.git import Repo
from factory.graph import Factory, Graph, find_repo, spec_sections
from factory.journal import Journal, sections, stage_of
from factory.models import IMAGE_SUFFIXES, State

TICKET = re.compile(r"[A-Za-z][A-Za-z0-9]*-\d+")
# Node visits, far above what the rounds of one call can use
RECURSION_LIMIT = 1000
# An answer already checked against the run: it only has to be carried out
type Work = Callable[[], None]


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

    @property
    def journal(self) -> Journal:
        return self.factory.journal

    def state(self, ticket: str) -> State:
        snapshot = self.snapshot(ticket)
        if not snapshot.values:
            raise FactoryError(f"{ticket} has no run.")
        return State.model_validate(snapshot.values)

    def advance(self, ticket: str, value: State | Command[str] | None) -> None:
        """Runs the graph until it pauses or ends. A failure is a step too."""
        try:
            self.graph.invoke(value, self.config(ticket))
        except Exception as error:
            if failed := self.snapshot(ticket).next:
                detail = sections(step=failed[0], error=str(error))
                stage = stage_of(failed[0])
                self.journal.add(ticket.upper(), stage, "Step failed", detail)
                self.journal.fact(
                    ticket.upper(), "stopped", step=failed[0], reason=str(error)
                )
            raise

    def new_run(
        self,
        ticket: str,
        request: str,
        repo: str | None,
        images: Sequence[Path] = (),
    ) -> Work:
        snapshot = self.snapshot(ticket)
        if snapshot.next:
            raise FactoryError(f"{ticket} already has a run. Resume it.")
        if not request.strip():
            raise FactoryError("The ticket is empty.")
        names = [image.name for image in images]
        for image in images:
            if not image.is_file() or image.suffix.lower() not in IMAGE_SUFFIXES:
                raise FactoryError(f"{image} is not an image file.")
        if len(set(names)) != len(names):
            raise FactoryError("Two images of the ticket have the same name.")
        name = repo or self.factory.settings.prototypes_repo
        Repo(find_repo(self.factory.root, name)).require_ready()
        first = State(
            ticket=ticket.upper(),
            request=request,
            requested_repo=repo,
            images=names,
        )
        # The page needs the id of the run before its first step
        self.journal.begin(first.ticket)
        folder = self.journal.folder(first.ticket) / "ticket"
        for image in images:
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(image, folder / image.name)

        def work() -> None:
            self.checkpointer.delete_thread(first.ticket)
            self.advance(ticket, first)

        return work

    def answer(
        self,
        ticket: str,
        action: str,
        note: str = "",
        accept: Sequence[int] = (),
        reject: Sequence[int] = (),
    ) -> Work:
        """Checks the answer against the pause of the run, without changing it."""
        snapshot = self.snapshot(ticket)
        waiting = self.waiting(snapshot)
        stopped = waiting is None and bool(snapshot.next)
        if waiting:
            actions = waiting["actions"]
        elif stopped:
            actions = ["retry", "abandon"]
        else:
            raise FactoryError(f"{ticket} is not waiting for an answer.")
        if action not in actions:
            raise FactoryError(f"{action} is not valid now. Use: {', '.join(actions)}.")
        if action == "revise" and not note.strip():
            raise FactoryError(f"{action} needs a note with what to change.")
        if action == "decide" and waiting:
            pending = sorted(f["id"] for f in waiting.get("findings", []))
            if sorted([*accept, *reject]) != pending:
                raise FactoryError(
                    f"Accept or reject each of these findings once: {pending}."
                )
        reply = {"action": action, "note": note, "accept": list(accept)}

        def work() -> None:
            self.record_decision(ticket, action, note, accept, reject)
            if not stopped:
                self.advance(ticket, Command(resume=reply))
                return
            if action == "abandon":
                # A stopped run leaves as if the user had abandoned the spec
                self.graph.update_state(
                    self.config(ticket),
                    {"decision": "abandon"},
                    as_node="approve_spec",
                )
            self.advance(ticket, None)

        return work

    def record_decision(
        self,
        ticket: str,
        action: str,
        note: str,
        accept: Sequence[int],
        reject: Sequence[int],
    ) -> None:
        state = self.state(ticket)
        step = self.snapshot(ticket).next[0]
        stage = stage_of(step)
        detail = sections(
            note=note,
            fix=", ".join(map(str, accept)),
            leave=", ".join(map(str, reject)),
        )
        # A retry repeats a step and decides nothing about the screenshot
        if step == "approve_screen" and action != "retry":
            titles = {
                "approve": "Screenshot approved",
                "revise": "Screenshot: changes requested",
                "abandon": "Screenshot: run abandoned",
            }
            self.journal.add(state.ticket, stage, titles[action], detail)
            self.journal.fact(
                state.ticket, "decision", on="screenshot", action=action, note=note
            )
            return
        if action == "approve" and state.spec:
            self.journal.add(state.ticket, stage, "Spec approved", detail)
            self.journal.fact(
                state.ticket,
                "spec_approved",
                spec=state.spec.model_dump(),
                detail=spec_sections(state.spec, state.repo),
            )
            return
        self.journal.add(state.ticket, stage, f"Decision: {action}", detail)
        self.journal.fact(
            state.ticket,
            "decision",
            action=action,
            note=note,
            accept=list(accept),
            reject=list(reject),
        )

    def failed_step(self, ticket: str) -> Work:
        snapshot = self.snapshot(ticket)
        if not snapshot.next or self.waiting(snapshot):
            raise FactoryError(f"{ticket} has no failed step.")
        return self.answer(ticket, "retry")

    def start(
        self,
        ticket: str,
        request: str,
        repo: str | None,
        images: Sequence[Path] = (),
    ) -> dict[str, object]:
        self.new_run(ticket, request, repo, images)()
        return self.report(ticket)

    def resume(
        self,
        ticket: str,
        action: str,
        note: str = "",
        accept: Sequence[int] = (),
        reject: Sequence[int] = (),
    ) -> dict[str, object]:
        self.answer(ticket, action, note, accept, reject)()
        return self.report(ticket)

    def retry(self, ticket: str) -> dict[str, object]:
        self.failed_step(ticket)()
        return self.report(ticket)

    def report(self, ticket: str) -> dict[str, object]:
        snapshot, state = self.snapshot(ticket), self.state(ticket)
        report: dict[str, object] = {
            "ticket": state.ticket,
            "rounds": state.rounds,
            "list_price_usd": round(state.cost_usd, 2),
        }
        if waiting := self.waiting(snapshot):
            return {**report, "status": "waiting", **waiting}
        if snapshot.next:
            return {**report, "status": "stopped", "step": snapshot.next[0]}
        if state.outcome == "unresolved":
            report["reason"] = state.feedback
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
