"""Starts, resumes and reports runs. One run per ticket."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NotRequired, TypedDict, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command, StateSnapshot

from factory.errors import FactoryError
from factory.git import Repo
from factory.graph import Factory, Graph, spec_sections
from factory.journal import Journal, sections, stage_of
from factory.models import State
from factory.settings import find_repo
from factory.view import page_state

TICKET = re.compile(r"[A-Za-z][A-Za-z0-9]*-\d+")
# Node visits, far above what the iterations of one call can use
RECURSION_LIMIT = 1000
# What each answer of the user leads to, as its step says
DECISIONS = {
    "approve": "The worker builds the spec as the analyst wrote it.",
    "revise": "The analyst writes the spec again with the changes asked for.",
    "continue": "The worker goes on in the same iteration.",
    "retry": "The failed step runs again.",
    "abandon": "The run ends without finishing the work.",
}
# An answer already checked against the run: it only has to be carried out
type Work = Callable[[], None]


class Waiting(TypedDict):
    """What an interrupted run shows. The rest depends on what it waits for."""

    waiting_for: str
    actions: list[str]
    repo: str
    # The spec, when the run waits for its approval
    spec: NotRequired[dict[str, object]]
    # What blocks the worker, when that is why the run waits
    reason: NotRequired[str]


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
            snapshot = self.snapshot(ticket)
            if failed := snapshot.next:
                detail = sections(step=failed[0], error=str(error))
                stage = stage_of(failed[0])
                self.journal.add(
                    ticket.upper(),
                    stage,
                    "Step failed",
                    detail,
                    iteration=snapshot.values.get("iteration", 0),
                )
                self.journal.fact(
                    ticket.upper(), "stopped", step=failed[0], reason=str(error)
                )
            raise

    def new_run(
        self,
        ticket: str,
        request: str,
        repo: str | None,
        review_effort: Literal["", "high"] = "",
    ) -> Work:
        snapshot = self.snapshot(ticket)
        if snapshot.next:
            raise FactoryError(f"{ticket} already has a run. Resume it.")
        if not request.strip():
            raise FactoryError("The ticket is empty.")
        name = repo or self.factory.settings.prototypes_repo
        Repo(find_repo(self.factory.root, name)).require_ready()
        first = State(
            ticket=ticket.upper(),
            request=request,
            requested_repo=repo,
            review_effort=review_effort,
        )
        # The previous run may have been cut before its log was written
        if self.journal.steps(first.ticket):
            outcome = snapshot.values.get("outcome", "")
            reason = snapshot.values["feedback"] if outcome == "unresolved" else ""
            self.keep_log(ticket, outcome or "stopped", reason)
        # A new run has its own state, an empty history and its own id. The old
        # state goes first: it never stands next to the history of another run.
        self.checkpointer.delete_thread(first.ticket)
        self.journal.begin(first.ticket)
        detail = sections(ticket=request)
        self.journal.add(first.ticket, "Spec", "Ticket received", detail)
        return lambda: self.advance(ticket, first)

    def view(
        self, ticket: str, status: str, reason: str = "", pause: object = None
    ) -> dict[str, object]:
        """What the page of the run shows."""
        snapshot = self.snapshot(ticket)
        return page_state(
            self.journal,
            ticket.upper(),
            self.factory.settings.ticket_url,
            snapshot.values,
            snapshot.next,
            status,
            reason,
            pause,
        )

    def keep_log(self, ticket: str, status: str, reason: str = "") -> None:
        state = self.view(ticket, status, reason)
        self.journal.keep_log(ticket.upper(), state)

    def answer(self, ticket: str, action: str, note: str = "") -> Work:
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
        reply = {"action": action, "note": note}

        def work() -> None:
            self.record_decision(ticket, action, note)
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

    def record_decision(self, ticket: str, action: str, note: str) -> None:
        state = self.state(ticket)
        stage = stage_of(self.snapshot(ticket).next[0])
        detail = sections(what_happened=DECISIONS[action], note=note)
        if action == "approve" and state.spec:
            self.journal.add(
                state.ticket,
                stage,
                "Spec approved",
                detail,
                iteration=state.iteration,
            )
            self.journal.fact(
                state.ticket,
                "spec_approved",
                spec=state.spec.model_dump(),
                detail=spec_sections(state.spec, state.repo),
            )
            return
        title = f"Decision: {action}"
        self.journal.add(state.ticket, stage, title, detail, iteration=state.iteration)
        self.journal.fact(state.ticket, "decision", action=action, note=note)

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
        review_effort: Literal["", "high"] = "",
    ) -> dict[str, object]:
        self.new_run(ticket, request, repo, review_effort)()
        return self.report(ticket)

    def resume(self, ticket: str, action: str, note: str = "") -> dict[str, object]:
        self.answer(ticket, action, note)()
        return self.report(ticket)

    def retry(self, ticket: str) -> dict[str, object]:
        self.failed_step(ticket)()
        return self.report(ticket)

    def report(self, ticket: str) -> dict[str, object]:
        snapshot, state = self.snapshot(ticket), self.state(ticket)
        report: dict[str, object] = {
            "ticket": state.ticket,
            "iterations": state.iteration,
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
