"""The flow: PO, user approval, worker, checks, QA, delivery and review.

A change to the UI also has its screenshots and the user's approval of them.
"""

import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from factory import prompts
from factory.agent import Agent
from factory.checks import (
    draft_blocker,
    drop_screenshot,
    invalid_command,
    run_checks,
    screenshot_name,
    take_screenshot,
)
from factory.errors import FactoryError
from factory.git import Repo, RunBranch
from factory.journal import Journal, Section, Stage, sections
from factory.models import (
    IMAGE_SUFFIXES,
    Finding,
    Review,
    Scores,
    Spec,
    State,
    UiCheck,
    WorkerReport,
)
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
# Characters of a diff that the history keeps
HISTORY_DIFF_LIMIT = 20_000


def log(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def find_repo(root: Path, name: str) -> Path:
    path = root / name
    if Path(name).name != name or not (path / ".git").exists():
        raise FactoryError(f"There is no repo named {name} in {root}.")
    return path


def ui_problems(
    ui: UiCheck, folder: Path, repo: Path, images: Sequence[str]
) -> list[str]:
    problems: list[str] = []
    suffix = Path(ui.image).suffix.lower()
    if suffix not in IMAGE_SUFFIXES or not screenshot_name(folder, ui.image, repo):
        kinds = ", ".join(IMAGE_SUFFIXES)
        problems.append(f"{ui.image} must be a file of the repo ending in {kinds}.")
    if ui.reference is not None and ui.reference not in images:
        problems.append(f"The ticket came with no image named {ui.reference}.")
    return problems


def spec_problems(
    spec: Spec, repo: Path, prototypes: Path, images: Sequence[str] = ()
) -> list[str]:
    commands = [*spec.commands, *(spec.ui.commands if spec.ui else [])]
    problems = [p for c in commands if (p := invalid_command(c))]
    folder = (repo / spec.path).resolve()
    if spec.ui:
        problems += ui_problems(spec.ui, folder, repo, images)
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
    lines += [f"- Screen: {text}" for text in review.screen_differences]
    if review.tests_weakened:
        lines.append("- Tests were weakened. Restore them and fix the code.")
    return "\n".join(lines)


def pull_request_body(ticket: str, spec: Spec, missing: str = "") -> str:
    body = f"{spec.summary}\n\nTicket: {ticket}"
    return f"{body}\n\n## Still missing\n\n{missing}" if missing else body


def spec_sections(spec: Spec, repo: str) -> list[Section]:
    questions = [
        "\n".join(
            [q.question, q.context, *(f"- {o.answer}: {o.effect}" for o in q.options)]
        )
        for q in spec.questions
    ]
    return sections(
        summary=spec.summary,
        criteria="\n".join(f"- {c}" for c in spec.criteria),
        repo=Path(repo).name,
        mode=f"{spec.mode}, in {spec.path}",
        commands="\n".join(spec.commands),
        open_questions="\n\n".join(questions),
        screenshot=ui_text(spec.ui) if spec.ui else "",
    )


def ui_text(ui: UiCheck) -> str:
    return "\n".join(
        [
            "Commands:",
            *ui.commands,
            f"Image: {ui.image}",
            f"Before the change: {'yes' if ui.before else 'no'}",
            f"Image of the ticket: {ui.reference or 'none'}",
        ]
    )


def findings_text(findings: list[Finding]) -> str:
    marks = {None: "", True: "[fix] ", False: "[leave] "}
    return "\n\n".join(
        f"{f.id}. {marks[f.accepted]}"
        + ("" if f.score is None else f"(score {f.score}/10) ")
        + f.text
        for f in findings
    )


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
    journal: Journal
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic

    # Helpers

    def folder(self, state: State) -> Path:
        return (Path(state.repo) / self.spec(state).path).resolve()

    def spec(self, state: State) -> Spec:
        if state.spec is None:
            raise FactoryError("The run has no spec yet.")
        return state.spec

    def ui(self, state: State) -> UiCheck:
        if (ui := self.spec(state).ui) is None:
            raise FactoryError("The spec has no UI check.")
        return ui

    def screens(self, state: State) -> dict[str, Path]:
        """The images of a change to the UI, in the folder of the run."""
        ui = self.spec(state).ui
        if ui is None:
            return {}
        run = self.journal.folder(state.ticket)
        suffix = Path(ui.image).suffix.lower()
        screens = {"after": run / f"after{suffix}"}
        if ui.before:
            screens["before"] = run / f"before{suffix}"
        if ui.reference:
            screens["reference"] = run / "ticket" / ui.reference
        return screens

    def screenshot(self, state: State, name: str) -> str:
        return take_screenshot(
            self.run_branch(state),
            self.folder(state),
            self.ui(state),
            self.screens(state)[name],
            self.settings.command_timeout_minutes * 60,
        )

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
        previous = state.spec
        home = find_repo(self.root, requested) if requested else self.prototypes_repo()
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
                    images=state.images,
                ),
                Spec,
                model=self.settings.models.po,
                folder=home,
                repo=home,
            )
            cost += answer.cost_usd
            spec = answer.value
            repo = home
            if spec.mode == "prototype":
                repo = self.prototypes_repo()
            problems = spec_problems(
                spec, repo, repo / self.settings.prototypes_dir, state.images
            )
            if not requested and spec.mode == "project":
                problems.append("The ticket names no repo: use prototype.")
            if not problems:
                detail = spec_sections(spec, str(repo))
                self.journal.add(state.ticket, "Spec", "Spec written", detail)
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
        base, branch = Repo(Path(state.repo)).create_branch(state.ticket)
        log(f"Branch {branch} from {base}")
        self.journal.add(state.ticket, "Worker", f"Branch {branch} from {base}")
        return {
            "rounds": 0,
            "limit": self.settings.max_rounds,
            "feedback": "",
            "note": "",
            "base": base,
            "branch": branch,
        }

    def capture_before(self, state: State) -> Update:
        log("Screenshot: before the change")
        if failure := self.screenshot(state, "before"):
            raise FactoryError(failure)
        self.journal.add(state.ticket, "Worker", "Screenshot before the change")
        return {}

    def worker(self, state: State) -> Update:
        rounds = state.rounds + 1
        log(f"Worker: round {rounds} of {state.limit}")
        repo, folder, spec = Path(state.repo), self.folder(state), self.spec(state)
        branch = self.run_branch(state)
        branch.verify()
        folder.mkdir(parents=True, exist_ok=True)
        accepted = [f.text for f in state.findings if f.accepted]
        answer = self.agent(
            prompts.worker_prompt(
                state.request,
                spec,
                self.rules(repo, folder),
                state.feedback,
                accepted,
            ),
            WorkerReport,
            model=self.settings.models.worker,
            folder=folder,
            repo=repo,
            commands=[*spec.commands, *(spec.ui.commands if spec.ui else [])],
        )
        if spec.ui:
            drop_screenshot(branch, folder, spec.ui)
        # A repeated round keeps what the failed attempt changed
        tree = branch.snapshot()
        files, diff = branch.changes(state.tree or "HEAD", tree)
        if len(diff) > HISTORY_DIFF_LIMIT:
            diff = f"{diff[:HISTORY_DIFF_LIMIT]}\n[The diff is cut]"
        why = state.feedback or "\n\n".join(accepted) or "First build of the spec."
        self.journal.add(
            state.ticket,
            "Worker",
            f"Round {rounds}",
            sections(
                why_this_round=why,
                files_touched="\n".join(files) or "None.",
                changes_in_this_round=diff,
                worker_summary=answer.value.summary,
            ),
        )
        return {"rounds": rounds, "tree": tree, "cost_usd": answer.cost_usd}

    def check(self, state: State) -> Update:
        log("Checks: tests and linter")
        failure = run_checks(
            self.run_branch(state),
            self.folder(state),
            self.spec(state).commands,
            self.settings.command_timeout_minutes * 60,
        )
        self.record_verdict(state, "Checks", "Checks passed", "Checks failed", failure)
        return {"feedback": failure}

    def capture(self, state: State) -> Update:
        log("Screenshot: after the change")
        failure = self.screenshot(state, "after")
        self.record_verdict(
            state, "Checks", "Screenshot taken", "Screenshot failed", failure
        )
        return {"feedback": failure}

    def qa(self, state: State) -> Update:
        log("QA: reviewing the change")
        repo, folder, spec = Path(state.repo), self.folder(state), self.spec(state)
        diff = self.run_branch(state).staged_diff()
        screens = self.screens(state)
        answer = self.agent(
            prompts.qa_prompt(spec, self.rules(repo, folder), diff, screens),
            Review,
            model=self.settings.models.qa,
            folder=folder,
            repo=repo,
            reads=self.journal.folder(state.ticket) if screens else None,
        )
        review = answer.value
        if not {"before", "reference"} & screens.keys():
            review = review.model_copy(update={"screen_differences": []})
        feedback = review_feedback(review, spec)
        self.record_verdict(state, "QA", "QA approved", "QA rejected", feedback)
        return {"feedback": feedback, "cost_usd": answer.cost_usd}

    def approve_screen(self, state: State) -> Update:
        answer = interrupt(
            {
                "waiting_for": "screen",
                "actions": ["approve", "revise", "abandon"],
                "repo": Path(state.repo).name,
                "branch": state.branch,
                "pr_url": state.pr_url,
                "images": {k: str(v) for k, v in self.screens(state).items()},
            }
        )
        feedback = answer["note"].strip() if answer["action"] == "revise" else ""
        return {"decision": answer["action"], "feedback": feedback}

    def unresolved(self, state: State) -> Update:
        """The rounds ran out: nothing is asked and nothing is added."""
        log("Delivery: the rounds ran out")
        branch = self.run_branch(state)
        url, blocker = state.pr_url, ""
        if url:
            branch.abandon(f"factory {state.ticket}", state.head)
        else:
            url, blocker = self.open_draft(state, branch)
        self.journal.add(
            state.ticket,
            "PR",
            "Round limit reached",
            sections(
                why_it_was_rejected=state.feedback,
                draft_not_opened=blocker,
                pull_request=url,
            ),
            url,
        )
        self.journal.fact(
            state.ticket, "stopped", rounds=state.rounds, reason=state.feedback
        )
        return {"outcome": "unresolved", "pr_url": url}

    def open_draft(self, state: State, branch: RunBranch) -> tuple[str, str]:
        """The URL of the draft, or why the work went to the stash instead."""
        spec, message = self.spec(state), f"factory {state.ticket}"
        head = branch.head()
        if not (blocker := draft_blocker(branch)):
            try:
                branch.commit(spec.title)
            except FactoryError as error:
                blocker = str(error)
        if blocker:
            branch.abandon(message, head)
            return "", blocker
        body = pull_request_body(state.ticket, spec, state.feedback)
        url = branch.deliver(spec.title, body, draft=True)
        self.journal.fact(state.ticket, "pull_request", url=url, draft=True)
        branch.abandon(message)
        return url, ""

    def deliver(self, state: State) -> Update:
        log("Delivery: opening the pull request")
        spec = self.spec(state)
        body = pull_request_body(state.ticket, spec)
        branch = self.run_branch(state)
        url = branch.deliver(spec.title, body)
        detail = sections(pull_request=url)
        self.journal.add(state.ticket, "PR", "Pull request opened", detail, url)
        self.journal.fact(state.ticket, "pull_request", url=url, draft=False)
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
        detail = sections(findings=findings_text(findings) or "No findings.")
        self.journal.add(state.ticket, "PR", "Review received", detail, state.pr_url)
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
                    )
                    for f in state.findings
                ]
                detail = sections(findings=findings_text(findings))
                self.journal.add(
                    state.ticket, "PR", "Review scored", detail, state.pr_url
                )
                return {
                    "findings": [f.model_dump() for f in findings],
                    "cost_usd": cost,
                }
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
        self.journal.add(state.ticket, "PR", "Fix pushed", url=state.pr_url)
        return {"head": branch.head(), "fixes": state.fixes + 1}

    def note_pending(self, state: State) -> Update:
        self.note_on_pr(state, state.findings)
        detail = sections(findings=findings_text(state.findings))
        self.journal.add(
            state.ticket, "PR", "Findings left pending", detail, state.pr_url
        )
        return {}

    def finish(self, state: State) -> Update:
        self.run_branch(state).leave()
        self.journal.add(state.ticket, "PR", "Ready to review", url=state.pr_url)
        return {"outcome": "delivered"}

    def abandon(self, state: State) -> Update:
        if state.branch:
            self.run_branch(state).abandon(f"factory {state.ticket}", state.head)
        self.journal.add(state.ticket, "PR", "Run abandoned", url=state.pr_url)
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

    def after_prepare(self, state: State) -> Literal["capture_before", "worker"]:
        ui = self.spec(state).ui
        return "capture_before" if ui and ui.before else "worker"

    def after_check(
        self, state: State
    ) -> Literal["capture", "qa", "worker", "unresolved"]:
        if state.feedback:
            return self.next_round(state)
        return "capture" if self.spec(state).ui else "qa"

    def after_capture(self, state: State) -> Literal["qa", "worker", "unresolved"]:
        return self.next_round(state) if state.feedback else "qa"

    def after_qa(
        self, state: State
    ) -> Literal["approve_screen", "deliver", "push_fix", "worker", "unresolved"]:
        if state.feedback:
            return self.next_round(state)
        return "approve_screen" if self.spec(state).ui else self.publish(state)

    def after_screen(
        self, state: State
    ) -> Literal["deliver", "push_fix", "worker", "unresolved", "abandon"]:
        match state.decision:
            case "approve":
                return self.publish(state)
            case "revise":
                return self.next_round(state)
            case _:
                return "abandon"

    def publish(self, state: State) -> Literal["deliver", "push_fix"]:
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

    def next_round(self, state: State) -> Literal["worker", "unresolved"]:
        return "worker" if state.rounds < state.limit else "unresolved"

    def record_verdict(
        self, state: State, stage: Stage, passed: str, failed: str, reason: str
    ) -> None:
        """A rejection is also a fact of the run."""
        title = failed if reason else passed
        self.journal.add(state.ticket, stage, title, sections(reason=reason))
        if reason:
            self.journal.fact(
                state.ticket, "rejected", round=state.rounds, reason=reason
            )

    def build(self, checkpointer: BaseCheckpointSaver[str]) -> Graph:
        graph = StateGraph(State)
        graph.add_node("po", self.po)
        graph.add_node("approve_spec", self.approve_spec)
        graph.add_node("prepare", self.prepare)
        graph.add_node("capture_before", self.capture_before)
        graph.add_node("worker", self.worker)
        graph.add_node("check", self.check)
        graph.add_node("capture", self.capture)
        graph.add_node("qa", self.qa)
        graph.add_node("approve_screen", self.approve_screen)
        graph.add_node("unresolved", self.unresolved)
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
        graph.add_conditional_edges("prepare", self.after_prepare)
        graph.add_edge("capture_before", "worker")
        graph.add_edge("worker", "check")
        graph.add_conditional_edges("check", self.after_check)
        graph.add_conditional_edges("capture", self.after_capture)
        graph.add_conditional_edges("qa", self.after_qa)
        graph.add_conditional_edges("approve_screen", self.after_screen)
        graph.add_conditional_edges("deliver", self.after_deliver)
        graph.add_conditional_edges("await_review", self.after_review)
        graph.add_edge("score", "decide")
        graph.add_conditional_edges("decide", self.after_decide)
        graph.add_conditional_edges("apply_review", self.after_apply)
        graph.add_edge("push_fix", "await_review")
        graph.add_edge("note_pending", "finish")
        graph.add_edge("unresolved", END)
        graph.add_edge("finish", END)
        graph.add_edge("abandon", END)
        return graph.compile(checkpointer=checkpointer)
