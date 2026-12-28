"""The flow: analyst, user approval, worker, checks, reviewer and delivery."""

import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from factory import prompts
from factory.agent import Agent
from factory.checks import draft_blocker, invalid_command, run_checks
from factory.errors import FactoryError
from factory.git import Repo, RunBranch
from factory.journal import Journal, Section, Stage, sections
from factory.models import Finding, Review, Spec, State
from factory.review import pr_agent_workflows, wait_for_review
from factory.roles import Roles
from factory.settings import Settings

# Only the fields of State that a node changes
type Update = dict[str, object]
type Graph = CompiledStateGraph[State]

ANSWER_ATTEMPTS = 2
# A finding goes to the worker from this score on
FIX_SCORE = 5
# Characters of a diff that the history keeps
HISTORY_DIFF_LIMIT = 20_000
# Why an accepted finding stays unfixed once the run is at its limit
NO_ITERATIONS = "The run has no iterations left to finish the fix."


def log(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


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


def pull_request_body(
    ticket: str, spec: Spec, missing: str = "", effort: str = ""
) -> str:
    body = f"{spec.summary}\n\nTicket: {ticket}"
    if effort:
        # The workflow of PR Agent looks for this exact text
        body += f"\nReview effort: {effort}"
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
    )


def findings_text(findings: list[Finding]) -> str:
    marks = {None: "", True: "[fix] ", False: "[leave] "}
    return "\n\n".join(
        f"{f.id}. {marks[f.accepted]}"
        + ("" if f.score is None else f"(score {f.score}/10) ")
        + f.text
        + (f"\nWhy: {f.reason}" if f.reason else "")
        for f in findings
    )


def finding_note(finding: Finding) -> str:
    why = ", its fix changes the spec" if finding.changes_spec else ""
    note = (
        f"🤖 Review finding not fixed{why} (score {finding.score}/10)."
        f"\n\n**Why:** {finding.reason}"
    )
    # The thread of an inline comment already shows the finding
    return note if finding.comment_id else f"{note}\n\n---\n\n{finding.text}"


@dataclass(frozen=True)
class Factory:
    settings: Settings
    root: Path
    agent: Agent
    journal: Journal
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic

    # Helpers

    @property
    def roles(self) -> Roles:
        return Roles(self.settings, self.root, self.agent)

    def run_branch(self, state: State) -> RunBranch:
        return RunBranch(Repo(Path(state.repo)), state.base, state.branch)

    def note_on_pr(self, state: State, findings: list[Finding]) -> None:
        """Answers each finding once, even when the step is repeated.

        An inline finding is answered in its thread, any other in a comment.
        """
        if not findings:
            return
        repo = Repo(Path(state.repo))
        number = state.pr_url.rstrip("/").rsplit("/", 1)[-1]
        posted = {
            (c.get("in_reply_to_id"), c["body"].replace("\r\n", "\n").strip())
            for c in repo.issue_comments(number) + repo.review_comments(number)
        }
        for finding in findings:
            body = finding_note(finding)
            if (finding.comment_id, body.strip()) in posted:
                continue
            if finding.comment_id:
                repo.reply(number, finding.comment_id, body)
            else:
                repo.comment(state.pr_url, body)

    def add_step(
        self,
        state: State,
        stage: Stage,
        title: str,
        detail: list[Section] | None = None,
        url: str = "",
    ) -> None:
        self.journal.add(
            state.ticket, stage, title, detail, url, iteration=state.iteration
        )

    # Nodes

    def analyst(self, state: State) -> Update:
        log("Analyst: writing the spec")
        previous = state.spec
        home = self.roles.home_repo(state)
        note, cost = state.note, 0.0
        if state.revising and not note:
            note = prompts.revision_note(
                [f.text for f in state.findings if f.accepted and f.changes_spec]
            )
        problems: list[str] = []
        for _ in range(ANSWER_ATTEMPTS):
            answer = self.roles.analyst_spec(
                state, previous, "\n".join([note, *problems])
            )
            cost += answer.cost_usd
            spec = answer.value
            repo = home
            if spec.mode == "prototype":
                repo = self.roles.prototypes_repo()
            problems = spec_problems(spec, repo, repo / self.settings.prototypes_dir)
            if not state.requested_repo and spec.mode == "project":
                problems.append("The ticket names no repo: use prototype.")
            approved = state.spec if state.revising else None
            if approved and (spec.mode, spec.path) != (approved.mode, approved.path):
                problems.append("Keep the mode and the path of the previous spec.")
            if not problems:
                detail = spec_sections(spec, str(repo))
                self.add_step(state, "Spec", "Spec written", detail)
                # The commands are what the worker may run: new ones need the user
                automatic = bool(
                    approved
                    and not state.note
                    and not spec.questions
                    and spec.commands == approved.commands
                )
                if automatic:
                    self.journal.fact(
                        state.ticket,
                        "spec_approved",
                        spec=spec.model_dump(),
                        detail=detail,
                    )
                return {
                    "decision": "approve" if automatic else "",
                    "spec": spec.model_dump(),
                    "repo": str(repo),
                    "note": "",
                    "cost_usd": cost,
                }
            previous = spec
        raise FactoryError(f"The analyst wrote an invalid spec: {' '.join(problems)}")

    def approve_spec(self, state: State) -> Update:
        answer = interrupt(
            {
                "waiting_for": "spec",
                "actions": ["approve", "revise", "abandon"],
                "repo": Path(state.repo).name,
                "spec": state.current_spec.model_dump(),
            }
        )
        return {"decision": answer["action"], "note": answer["note"]}

    def prepare(self, state: State) -> Update:
        base, branch = Repo(Path(state.repo)).create_branch(state.ticket)
        log(f"Branch {branch} from {base}")
        title = f"Branch {branch} from {base}"
        self.journal.add(state.ticket, "Worker", title, iteration=1)
        return {
            "iteration": 1,
            "limit": self.settings.max_iterations,
            "feedback": "",
            "note": "",
            "base": base,
            "branch": branch,
        }

    def next_iteration(self, state: State) -> Update:
        """Every step back to an earlier stage goes through here."""
        return {"iteration": state.iteration + 1}

    def worker(self, state: State) -> Update:
        log(f"Worker: iteration {state.iteration} of {state.limit}")
        branch = self.run_branch(state)
        branch.verify()
        state.folder.mkdir(parents=True, exist_ok=True)
        answer = self.roles.worker(state)
        # A repeated step keeps what the failed attempt changed
        tree = branch.snapshot()
        files, diff = branch.changes(state.tree or "HEAD", tree)
        if len(diff) > HISTORY_DIFF_LIMIT:
            diff = f"{diff[:HISTORY_DIFF_LIMIT]}\n[The diff is cut]"
        accepted = "\n\n".join(state.accepted_findings)
        why = state.feedback or accepted or "First build of the spec."
        blocked = answer.value.blocked.strip()
        title = "Review findings fixed" if state.pr_url else "Change written"
        self.add_step(
            state,
            "Worker",
            "Worker blocked" if blocked else title,
            sections(
                blocked_by=blocked,
                why_this_iteration=why,
                files_touched="\n".join(files) or "None.",
                changes_in_this_iteration=diff,
                worker_summary=answer.value.summary,
            ),
        )
        if blocked:
            self.journal.fact(state.ticket, "stopped", step="worker", reason=blocked)
        return {
            "revising": False,
            "tree": tree,
            "blocked": blocked,
            "cost_usd": answer.cost_usd,
        }

    def ask_user(self, state: State) -> Update:
        answer = interrupt(
            {
                "waiting_for": "worker",
                "actions": ["continue", "abandon"],
                "repo": Path(state.repo).name,
                "branch": state.branch,
                "reason": state.blocked,
            }
        )
        reply = answer["note"].strip() or "It is solved. Go on."
        lines = [
            state.feedback,
            f"The worker was blocked: {state.blocked}",
            f"The user answered: {reply}",
        ]
        return {
            "decision": answer["action"],
            "blocked": "",
            "feedback": "\n\n".join(line for line in lines if line),
        }

    def check(self, state: State) -> Update:
        log("Checks: tests and linter")
        failure = run_checks(
            self.run_branch(state),
            state.folder,
            state.current_spec.commands,
            self.settings.command_timeout_minutes * 60,
        )
        self.record_verdict(state, "Checks", "Checks passed", "Checks failed", failure)
        return {"feedback": failure}

    def reviewer(self, state: State) -> Update:
        log("Reviewer: reading the change")
        diff = self.run_branch(state).staged_diff()
        answer = self.roles.reviewer(state, diff)
        review = answer.value
        feedback = review_feedback(review, state.current_spec)
        self.record_verdict(
            state, "Reviewer", "Change approved", "Change rejected", feedback
        )
        return {
            "feedback": feedback,
            "effort": review.effort,
            "effort_reason": review.effort_reason,
            "cost_usd": answer.cost_usd,
        }

    def unresolved(self, state: State) -> Update:
        """The iterations ran out: nothing is asked and nothing is added."""
        log("Delivery: the iterations ran out")
        branch = self.run_branch(state)
        url, blocker = state.pr_url, ""
        if url:
            self.note_on_pr(
                state,
                [
                    f.model_copy(update={"reason": NO_ITERATIONS})
                    for f in state.findings
                    if f.accepted
                ],
            )
            branch.abandon(f"factory {state.ticket}", state.head)
        else:
            url, blocker = self.open_draft(state, branch)
        self.add_step(
            state,
            "Reviewer",
            "Iteration limit reached",
            sections(
                still_missing=state.feedback,
                draft_not_opened=blocker,
                pull_request=url,
            ),
            url,
        )
        self.journal.fact(
            state.ticket,
            "stopped",
            iterations=state.iteration,
            reason=state.feedback,
        )
        return {"outcome": "unresolved", "pr_url": url}

    def open_draft(self, state: State, branch: RunBranch) -> tuple[str, str]:
        """The URL of the draft, or why the work went to the stash instead."""
        spec, message = state.current_spec, f"factory {state.ticket}"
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
        spec = state.current_spec
        branch = self.run_branch(state)
        reviewed = pr_agent_workflows(Path(state.repo))
        effort = state.effort if reviewed else ""
        body = pull_request_body(state.ticket, spec, effort=effort)
        url = branch.deliver(spec.title, body)
        why = f"{effort}: {state.effort_reason}" if effort else ""
        detail = sections(pull_request=url, review_effort=why)
        self.add_step(state, "Reviewer", "Pull request opened", detail, url)
        self.journal.fact(state.ticket, "pull_request", url=url, draft=False)
        return {"pr_url": url, "head": branch.head() if reviewed else ""}

    def await_review(self, state: State) -> Update:
        log("Review: waiting for PR Agent")
        repo = Path(state.repo)
        findings = wait_for_review(
            Repo(repo),
            state.pr_url,
            state.head,
            pr_agent_workflows(repo),
            self.sleep,
            self.clock,
        )
        detail = sections(findings=findings_text(findings) or "No findings.")
        self.add_step(state, "Reviewer", "Review received", detail, state.pr_url)
        return {"findings": [f.model_dump() for f in findings]}

    def score(self, state: State) -> Update:
        log("Reviewer: scoring the review")
        ids = [f.id for f in state.findings]
        note, cost = "", 0.0
        for _ in range(ANSWER_ATTEMPTS):
            answer = self.roles.reviewer_scores(state, note)
            cost += answer.cost_usd
            scores = {s.id: s for s in answer.value.scores}
            if sorted(s.id for s in answer.value.scores) == ids:
                findings = [
                    f.model_copy(
                        update={
                            "score": (found := scores[f.id]).score,
                            "changes_spec": found.changes_spec,
                            "reason": found.reason,
                            "accepted": found.score >= FIX_SCORE,
                        }
                    )
                    for f in state.findings
                ]
                detail = sections(findings=findings_text(findings))
                self.add_step(state, "Reviewer", "Review scored", detail, state.pr_url)
                return {
                    "findings": [f.model_dump() for f in findings],
                    "cost_usd": cost,
                }
            note = f"Score exactly these findings, each one once: {ids}"
        raise FactoryError("The reviewer did not score every finding.")

    def apply_review(self, state: State) -> Update:
        self.note_on_pr(state, [f for f in state.findings if not f.accepted])
        if state.iteration >= state.limit and state.accepted_findings:
            return {"feedback": "\n\n".join(state.accepted_findings)}
        revising = any(f.accepted and f.changes_spec for f in state.findings)
        return {"revising": revising, "note": ""}

    def push_fix(self, state: State) -> Update:
        log("Delivery: pushing the fix")
        branch = self.run_branch(state)
        branch.commit(f"Fix the review findings: {state.current_spec.title}")
        branch.push()
        self.add_step(state, "Reviewer", "Fix pushed", url=state.pr_url)
        return {"head": branch.head()}

    def finish(self, state: State) -> Update:
        self.run_branch(state).leave()
        self.add_step(state, "Ready for Approval", "Ready to review", url=state.pr_url)
        return {"outcome": "delivered"}

    def abandon(self, state: State) -> Update:
        if state.branch:
            self.run_branch(state).abandon(f"factory {state.ticket}", state.head)
        # The stage that the run had reached
        stage = "Worker" if state.branch else "Spec"
        if state.pr_url:
            stage = "Reviewer"
        self.add_step(state, stage, "Run abandoned", url=state.pr_url)
        return {"outcome": "abandoned"}

    # Routes

    def after_analyst(self, state: State) -> Literal["approve_spec", "worker"]:
        automatic = state.revising and state.decision == "approve"
        return "worker" if automatic else "approve_spec"

    def after_spec(
        self, state: State
    ) -> Literal["prepare", "worker", "analyst", "abandon"]:
        match state.decision:
            case "approve":
                # A revised spec already has its branch
                return "worker" if state.revising else "prepare"
            case "revise":
                return "analyst"
            case _:
                return "abandon"

    def after_worker(self, state: State) -> Literal["ask_user", "check"]:
        return "ask_user" if state.blocked else "check"

    def after_user(self, state: State) -> Literal["worker", "abandon"]:
        return "abandon" if state.decision == "abandon" else "worker"

    def after_check(
        self, state: State
    ) -> Literal["reviewer", "next_iteration", "unresolved"]:
        return self.step_back(state) if state.feedback else "reviewer"

    def after_reviewer(
        self, state: State
    ) -> Literal["deliver", "push_fix", "next_iteration", "unresolved"]:
        if state.feedback:
            return self.step_back(state)
        return "push_fix" if state.pr_url else "deliver"

    def after_deliver(self, state: State) -> Literal["await_review", "finish"]:
        return "await_review" if state.head else "finish"

    def after_review(self, state: State) -> Literal["score", "finish"]:
        return "score" if state.findings else "finish"

    def after_apply(
        self, state: State
    ) -> Literal["next_iteration", "unresolved", "finish"]:
        return self.step_back(state) if state.accepted_findings else "finish"

    def after_next(self, state: State) -> Literal["analyst", "worker"]:
        return "analyst" if state.revising else "worker"

    def step_back(self, state: State) -> Literal["next_iteration", "unresolved"]:
        return "next_iteration" if state.iteration < state.limit else "unresolved"

    def record_verdict(
        self, state: State, stage: Stage, passed: str, failed: str, reason: str
    ) -> None:
        """A rejection is also a fact of the run."""
        title = failed if reason else passed
        self.add_step(state, stage, title, sections(reason=reason))
        if reason:
            self.journal.fact(
                state.ticket, "rejected", iteration=state.iteration, reason=reason
            )

    def build(self, checkpointer: BaseCheckpointSaver[str]) -> Graph:
        graph = StateGraph(State)
        graph.add_node("analyst", self.analyst)
        graph.add_node("approve_spec", self.approve_spec)
        graph.add_node("prepare", self.prepare)
        graph.add_node("next_iteration", self.next_iteration)
        graph.add_node("worker", self.worker)
        graph.add_node("ask_user", self.ask_user)
        graph.add_node("check", self.check)
        graph.add_node("reviewer", self.reviewer)
        graph.add_node("unresolved", self.unresolved)
        graph.add_node("deliver", self.deliver)
        graph.add_node("await_review", self.await_review)
        graph.add_node("score", self.score)
        graph.add_node("apply_review", self.apply_review)
        graph.add_node("push_fix", self.push_fix)
        graph.add_node("finish", self.finish)
        graph.add_node("abandon", self.abandon)
        graph.add_edge(START, "analyst")
        graph.add_conditional_edges("analyst", self.after_analyst)
        graph.add_conditional_edges("approve_spec", self.after_spec)
        graph.add_edge("prepare", "worker")
        graph.add_conditional_edges("next_iteration", self.after_next)
        graph.add_conditional_edges("worker", self.after_worker)
        graph.add_conditional_edges("ask_user", self.after_user)
        graph.add_conditional_edges("check", self.after_check)
        graph.add_conditional_edges("reviewer", self.after_reviewer)
        graph.add_conditional_edges("deliver", self.after_deliver)
        graph.add_conditional_edges("await_review", self.after_review)
        graph.add_edge("score", "apply_review")
        graph.add_conditional_edges("apply_review", self.after_apply)
        graph.add_edge("push_fix", "finish")
        graph.add_edge("unresolved", END)
        graph.add_edge("finish", END)
        graph.add_edge("abandon", END)
        return graph.compile(checkpointer=checkpointer)
