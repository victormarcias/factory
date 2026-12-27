"""The flow: PO, user approval, worker, checks, QA, delivery and review."""

import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from factory import prompts
from factory.agent import Agent
from factory.checks import invalid_command, run_checks
from factory.errors import FactoryError
from factory.git import Repo, RunBranch
from factory.models import Finding, Review, Scores, Spec, State, WorkerReport
from factory.review import pr_agent_workflows, wait_for_review
from factory.settings import Settings

# Only the fields of State that a node changes
type Update = dict[str, object]
type Graph = CompiledStateGraph[State]

PO_ATTEMPTS = 2
# Times the findings of the review of a pull request go to the worker
MAX_FIXES = 2
# A score from here on goes to the worker, and from here on the user decides
FIX_SCORE = 7
ASK_SCORE = 5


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


def needs_user(finding: Finding) -> bool:
    asked = ASK_SCORE <= (finding.score or 0) < FIX_SCORE
    return finding.about_security or finding.changes_spec or asked


def finding_note(finding: Finding) -> str:
    score = "" if finding.score is None else f" (score {finding.score}/10)"
    state = "left pending" if finding.accepted is None else "not fixed"
    return f"🤖 Review finding {state}{score}:\n\n{finding.text}"


def spec_criterion(finding: Finding) -> str:
    return f"The review finding is resolved: {finding.text}"


@dataclass(frozen=True)
class Factory:
    settings: Settings
    root: Path
    agent: Agent
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic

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

    def run_branch(self, state: State) -> RunBranch:
        return RunBranch(Repo(Path(state.repo)), state.base, state.branch)

    def prototypes_repo(self) -> Path:
        return find_repo(self.root, self.settings.prototypes_repo)

    def note_on_pr(self, state: State, findings: list[Finding]) -> None:
        """Comments each finding once, even when the step is repeated."""
        if not findings:
            return
        repo = Repo(Path(state.repo))
        number = state.pr_url.rstrip("/").rsplit("/", 1)[-1]
        posted = {
            c["body"].replace("\r\n", "\n").strip() for c in repo.issue_comments(number)
        }
        for finding in findings:
            body = finding_note(finding)
            if body.strip() not in posted:
                repo.comment(state.pr_url, body)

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
        if state.branch:
            self.run_branch(state).verify()
            return fresh
        base, branch = Repo(Path(state.repo)).create_branch(state.ticket)
        log(f"Branch {branch} from {base}")
        return {**fresh, "base": base, "branch": branch}

    def worker(self, state: State) -> Update:
        rounds = state.rounds + 1
        log(f"Worker: round {rounds} of {state.limit}")
        repo, folder, spec = Path(state.repo), self.folder(state), self.spec(state)
        self.run_branch(state).verify()
        folder.mkdir(parents=True, exist_ok=True)
        answer = self.agent(
            prompts.worker_prompt(
                state.request,
                spec,
                self.rules(repo, folder),
                state.feedback,
                [f.text for f in state.findings if f.accepted],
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
        failure = run_checks(
            self.run_branch(state),
            self.folder(state),
            self.spec(state).commands,
            self.settings.command_timeout_minutes * 60,
        )
        return {"feedback": failure}

    def qa(self, state: State) -> Update:
        log("QA: reviewing the change")
        repo, folder, spec = Path(state.repo), self.folder(state), self.spec(state)
        diff = self.run_branch(state).staged_diff()
        answer = self.agent(
            prompts.qa_prompt(spec, self.rules(repo, folder), diff),
            Review,
            model=self.settings.models.qa,
            folder=folder,
            repo=repo,
        )
        feedback = review_feedback(answer.value, spec)
        return {"feedback": feedback, "cost_usd": answer.cost_usd}

    def ask_limit(self, state: State) -> Update:
        # An open pull request keeps its spec
        respec = [] if state.pr_url else ["respec"]
        answer = interrupt(
            {
                "waiting_for": "limit",
                "actions": ["more", *respec, "abandon"],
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
        spec = self.spec(state)
        body = pull_request_body(state.ticket, spec)
        branch = self.run_branch(state)
        url = branch.deliver(spec.title, body)
        reviewed = pr_agent_workflows(Path(state.repo))
        return {"pr_url": url, "head": branch.head() if reviewed else ""}

    def await_review(self, state: State) -> Update:
        log("Review: waiting for PR Agent")
        repo = Path(state.repo)
        texts = wait_for_review(
            Repo(repo),
            state.pr_url,
            state.head,
            pr_agent_workflows(repo),
            self.sleep,
            self.clock,
        )
        findings = [Finding(id=n, text=text) for n, text in enumerate(texts, 1)]
        return {"findings": [f.model_dump() for f in findings]}

    def score(self, state: State) -> Update:
        log("PO: scoring the review")
        repo, folder, spec = Path(state.repo), self.folder(state), self.spec(state)
        ids = [f.id for f in state.findings]
        note, cost = "", 0.0
        for _ in range(PO_ATTEMPTS):
            answer = self.agent(
                prompts.scores_prompt(
                    spec,
                    self.rules(repo, folder),
                    [f.text for f in state.findings],
                    note,
                ),
                Scores,
                model=self.settings.models.po,
                folder=folder,
                repo=repo,
            )
            cost += answer.cost_usd
            scores = {s.id: s for s in answer.value.scores}
            if sorted(s.id for s in answer.value.scores) == ids:
                findings = [
                    f.model_copy(
                        update={
                            "score": scores[f.id].score,
                            "changes_spec": scores[f.id].changes_spec,
                        }
                    ).model_dump()
                    for f in state.findings
                ]
                return {"findings": findings, "cost_usd": cost}
            note = f"Score exactly these findings, each one once: {ids}"
        raise FactoryError("The PO did not score every finding.")

    def decide(self, state: State) -> Update:
        pending = [f for f in state.findings if needs_user(f)]
        answer: dict[str, object] = {"action": "decide", "accept": []}
        if pending:
            answer = interrupt(
                {
                    "waiting_for": "review",
                    "actions": ["decide", "abandon"],
                    "repo": Path(state.repo).name,
                    "branch": state.branch,
                    "pr_url": state.pr_url,
                    "findings": [f.model_dump(exclude={"accepted"}) for f in pending],
                }
            )
        accepted = cast(list[int], answer.get("accept", []))
        findings = [
            f.model_copy(
                update={
                    "accepted": f.id in accepted
                    if needs_user(f)
                    else (f.score or 0) >= FIX_SCORE
                }
            ).model_dump()
            for f in state.findings
        ]
        return {"findings": findings, "decision": answer["action"]}

    def apply_review(self, state: State) -> Update:
        self.note_on_pr(state, [f for f in state.findings if not f.accepted])
        spec = self.spec(state)
        added = [
            spec_criterion(f) for f in state.findings if f.accepted and f.changes_spec
        ]
        criteria = list(dict.fromkeys([*spec.criteria, *added]))
        # The rounds start again only when there is something to fix
        fresh: Update = (
            {"rounds": 0, "limit": self.settings.max_rounds, "feedback": ""}
            if any(f.accepted for f in state.findings)
            else {}
        )
        return {
            **fresh,
            "spec": spec.model_copy(update={"criteria": criteria}).model_dump(),
        }

    def push_fix(self, state: State) -> Update:
        log("Delivery: pushing the fix")
        branch = self.run_branch(state)
        branch.commit(f"Fix the review findings: {self.spec(state).title}")
        branch.push()
        return {"head": branch.head(), "fixes": state.fixes + 1}

    def note_pending(self, state: State) -> Update:
        self.note_on_pr(state, state.findings)
        return {}

    def finish(self, state: State) -> Update:
        self.run_branch(state).leave()
        return {"outcome": "delivered"}

    def abandon(self, state: State) -> Update:
        if state.branch:
            self.run_branch(state).abandon(f"factory {state.ticket}", state.head)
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

    def after_qa(
        self, state: State
    ) -> Literal["deliver", "push_fix", "worker", "ask_limit"]:
        if state.feedback:
            return self.next_round(state)
        return "push_fix" if state.pr_url else "deliver"

    def after_deliver(self, state: State) -> Literal["await_review", "finish"]:
        return "await_review" if state.head else "finish"

    def after_review(self, state: State) -> Literal["score", "note_pending", "finish"]:
        if not state.findings:
            return "finish"
        return "score" if state.fixes < MAX_FIXES else "note_pending"

    def after_decide(self, state: State) -> Literal["apply_review", "abandon"]:
        return "abandon" if state.decision == "abandon" else "apply_review"

    def after_apply(self, state: State) -> Literal["worker", "finish"]:
        return "worker" if any(f.accepted for f in state.findings) else "finish"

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
        graph.add_node("await_review", self.await_review)
        graph.add_node("score", self.score)
        graph.add_node("decide", self.decide)
        graph.add_node("apply_review", self.apply_review)
        graph.add_node("push_fix", self.push_fix)
        graph.add_node("note_pending", self.note_pending)
        graph.add_node("finish", self.finish)
        graph.add_node("abandon", self.abandon)
        graph.add_edge(START, "po")
        graph.add_edge("po", "approve_spec")
        graph.add_conditional_edges("approve_spec", self.after_spec)
        graph.add_edge("prepare", "worker")
        graph.add_edge("worker", "check")
        graph.add_conditional_edges("check", self.after_check)
        graph.add_conditional_edges("qa", self.after_qa)
        graph.add_conditional_edges("ask_limit", self.after_limit)
        graph.add_conditional_edges("deliver", self.after_deliver)
        graph.add_conditional_edges("await_review", self.after_review)
        graph.add_edge("score", "decide")
        graph.add_conditional_edges("decide", self.after_decide)
        graph.add_conditional_edges("apply_review", self.after_apply)
        graph.add_edge("push_fix", "await_review")
        graph.add_edge("note_pending", "finish")
        graph.add_edge("finish", END)
        graph.add_edge("abandon", END)
        return graph.compile(checkpointer=checkpointer)
