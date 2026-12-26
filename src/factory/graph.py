"""The flow: PO, user approval, worker, checks, QA and delivery."""

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from factory import prompts
from factory.agent import Agent
from factory.checks import invalid_command, run_checks
from factory.errors import FactoryError
from factory.git import Repo
from factory.models import Review, Spec, State, WorkerReport
from factory.settings import Settings

# Only the fields of State that a node changes
type Update = dict[str, object]
type Graph = CompiledStateGraph[State]

PO_ATTEMPTS = 2


def log(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def find_repo(root: Path, name: str) -> Path:
    path = root / name
    if Path(name).name != name or not (path / ".git").exists():
        raise FactoryError(f"There is no repo named {name} in {root}.")
    return path


def spec_problems(spec: Spec, repo: Path, prototypes: Path) -> list[str]:
    problems = [p for c in spec.commands if (p := invalid_command(c))]
    folder = (repo / spec.path).resolve()
    if spec.mode == "prototype":
        if folder.parent != prototypes.resolve():
            problems.append(f"The path must be a folder inside {prototypes}.")
    elif not folder.is_relative_to(repo.resolve()) or not folder.is_dir():
        problems.append(f"{spec.path} is not a folder of the repo.")
    return problems


def review_feedback(review: Review, spec: Spec) -> str:
    """An empty text approves the change."""
    if len(review.results) != len(spec.criteria):
        return "The review did not cover every criterion. Check all of them."
    lines = [
        f"- Not met: {criterion}\n  {result.evidence}"
        for criterion, result in zip(spec.criteria, review.results, strict=True)
        if not result.met
    ]
    lines += [f"- Problem: {problem}" for problem in review.problems]
    if review.tests_weakened:
        lines.append("- Tests were weakened. Restore them and fix the code.")
    return "\n".join(lines)


def pull_request_body(ticket: str, spec: Spec) -> str:
    return f"{spec.summary}\n\nTicket: {ticket}"


@dataclass(frozen=True)
class Factory:
    settings: Settings
    root: Path
    agent: Agent

    # Helpers

    def folder(self, state: State) -> Path:
        return (Path(state.repo) / self.spec(state).path).resolve()

    def spec(self, state: State) -> Spec:
        if state.spec is None:
            raise FactoryError("The run has no spec yet.")
        return state.spec

    def rules(self, repo: Path, folder: Path) -> str:
        shared = self.settings.rules_file
        return prompts.rules(repo, folder, self.root / shared if shared else None)

    def prototypes_repo(self) -> Path:
        return find_repo(self.root, self.settings.prototypes_repo)

    # Nodes

    def po(self, state: State) -> Update:
        log("PO: writing the spec")
        requested = state.requested_repo
        locked = state.branch != ""
        previous = state.spec
        home = find_repo(self.root, requested) if requested else self.prototypes_repo()
        if locked:
            home = Path(state.repo)
        note, cost = state.note, 0.0
        problems: list[str] = []
        for _ in range(PO_ATTEMPTS):
            answer = self.agent(
                prompts.po_prompt(
                    state.request,
                    self.settings.prototypes_dir,
                    self.rules(home, home),
                    has_repo=bool(requested),
                    previous=previous,
                    note="\n".join([note, *problems]),
                    locked=locked,
                ),
                Spec,
                model=self.settings.models.po,
                folder=home,
                repo=home,
            )
            cost += answer.cost_usd
            spec = answer.value
            if locked and previous:
                spec = spec.model_copy(
                    update={"mode": previous.mode, "path": previous.path}
                )
            repo = home
            if spec.mode == "prototype":
                repo = self.prototypes_repo()
            problems = spec_problems(spec, repo, repo / self.settings.prototypes_dir)
            if not requested and spec.mode == "project":
                problems.append("The ticket names no repo: use prototype.")
            if not problems:
                return {
                    "spec": spec.model_dump(),
                    "repo": str(repo),
                    "note": "",
                    "cost_usd": cost,
                }
            previous = spec
        raise FactoryError(f"The PO wrote an invalid spec: {' '.join(problems)}")

    def approve_spec(self, state: State) -> Update:
        answer = interrupt(
            {
                "waiting_for": "spec",
                "actions": ["approve", "revise", "abandon"],
                "repo": Path(state.repo).name,
                "spec": self.spec(state).model_dump(),
            }
        )
        return {"decision": answer["action"], "note": answer["note"]}

    def prepare(self, state: State) -> Update:
        fresh: Update = {
            "rounds": 0,
            "limit": self.settings.max_rounds,
            "feedback": "",
            "note": "",
        }
        repo = Repo(Path(state.repo))
        branch = state.branch
        if branch:
            repo.require_branch(branch)
            return fresh
        base, branch = repo.create_branch(state.ticket)
        log(f"Branch {branch} from {base}")
        return {**fresh, "base": base, "branch": branch}

    def worker(self, state: State) -> Update:
        rounds = state.rounds + 1
        log(f"Worker: round {rounds} of {state.limit}")
        repo, folder, spec = Path(state.repo), self.folder(state), self.spec(state)
        Repo(repo).require_branch(state.branch)
        folder.mkdir(parents=True, exist_ok=True)
        answer = self.agent(
            prompts.worker_prompt(
                state.request,
                spec,
                self.rules(repo, folder),
                state.feedback,
            ),
            WorkerReport,
            model=self.settings.models.worker,
            folder=folder,
            repo=repo,
            commands=spec.commands,
        )
        return {"rounds": rounds, "cost_usd": answer.cost_usd}

    def check(self, state: State) -> Update:
        log("Checks: tests and linter")
        repo = Repo(Path(state.repo))
        repo.require_branch(state.branch)
        failure = run_checks(
            repo,
            self.folder(state),
            self.spec(state).commands,
            self.settings.command_timeout_minutes * 60,
        )
        return {"feedback": failure}

    def qa(self, state: State) -> Update:
        log("QA: reviewing the change")
        repo, folder, spec = Path(state.repo), self.folder(state), self.spec(state)
        answer = self.agent(
            prompts.qa_prompt(spec, self.rules(repo, folder), Repo(repo).staged_diff()),
            Review,
            model=self.settings.models.qa,
            folder=folder,
            repo=repo,
        )
        feedback = review_feedback(answer.value, spec)
        return {"feedback": feedback, "cost_usd": answer.cost_usd}

    def ask_limit(self, state: State) -> Update:
        answer = interrupt(
            {
                "waiting_for": "limit",
                "actions": ["more", "respec", "abandon"],
                "repo": Path(state.repo).name,
                "branch": state.branch,
                "rounds": state.rounds,
                "feedback": state.feedback,
            }
        )
        return {
            "decision": answer["action"],
            "note": answer["note"],
            "limit": state.rounds + answer["rounds"],
        }

    def deliver(self, state: State) -> Update:
        log("Delivery: opening the pull request")
        repo, spec = Repo(Path(state.repo)), self.spec(state)
        base, branch = state.base, state.branch
        repo.require_branch(branch)
        repo.commit(spec.title)
        repo.push(branch)
        url = repo.open_pull_request(
            base, branch, f"🤖 {spec.title}", pull_request_body(state.ticket, spec)
        )
        repo.switch(base)
        return {"outcome": "delivered", "pr_url": url}

    def abandon(self, state: State) -> Update:
        branch = state.branch
        if branch:
            repo = Repo(Path(state.repo))
            repo.require_branch(branch)
            repo.stash(f"factory {state.ticket}")
            repo.switch(state.base)
        return {"outcome": "abandoned"}

    # Routes

    def after_spec(self, state: State) -> Literal["prepare", "po", "abandon"]:
        match state.decision:
            case "approve":
                return "prepare"
            case "revise":
                return "po"
            case _:
                return "abandon"

    def after_check(self, state: State) -> Literal["qa", "worker", "ask_limit"]:
        return self.next_round(state) if state.feedback else "qa"

    def after_qa(self, state: State) -> Literal["deliver", "worker", "ask_limit"]:
        return self.next_round(state) if state.feedback else "deliver"

    def next_round(self, state: State) -> Literal["worker", "ask_limit"]:
        return "worker" if state.rounds < state.limit else "ask_limit"

    def after_limit(self, state: State) -> Literal["worker", "po", "abandon"]:
        match state.decision:
            case "more":
                return "worker"
            case "respec":
                return "po"
            case _:
                return "abandon"

    def build(self, checkpointer: BaseCheckpointSaver[str]) -> Graph:
        graph = StateGraph(State)
        graph.add_node("po", self.po)
        graph.add_node("approve_spec", self.approve_spec)
        graph.add_node("prepare", self.prepare)
        graph.add_node("worker", self.worker)
        graph.add_node("check", self.check)
        graph.add_node("qa", self.qa)
        graph.add_node("ask_limit", self.ask_limit)
        graph.add_node("deliver", self.deliver)
        graph.add_node("abandon", self.abandon)
        graph.add_edge(START, "po")
        graph.add_edge("po", "approve_spec")
        graph.add_conditional_edges("approve_spec", self.after_spec)
        graph.add_edge("prepare", "worker")
        graph.add_edge("worker", "check")
        graph.add_conditional_edges("check", self.after_check)
        graph.add_conditional_edges("qa", self.after_qa)
        graph.add_conditional_edges("ask_limit", self.after_limit)
        graph.add_edge("deliver", END)
        graph.add_edge("abandon", END)
        return graph.compile(checkpointer=checkpointer)
