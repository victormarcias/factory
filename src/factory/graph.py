"""The flow: analyst, user approval, worker, checks, reviewer and delivery."""

import shutil
import sys
import time
from collections import Counter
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
from factory.models import (
    TICKET_KINDS,
    WORKER_KINDS,
    Finding,
    Review,
    Spec,
    State,
    Verdicts,
)
from factory.review import pr_agent_workflows, wait_for_review
from factory.roles import Roles
from factory.sandbox import require_sandbox, scratch_folder
from factory.settings import Settings

# Only the fields of State that a node changes
type Update = dict[str, object]
type Graph = CompiledStateGraph[State]

ANSWER_ATTEMPTS = 2
# Characters of a diff that the history keeps
HISTORY_DIFF_LIMIT = 20_000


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
    return "\n\n".join(
        f"{f.id}. "
        + (f"[{f.kind}] " if f.kind else "")
        + ("(repeated) " if f.repeated else "")
        + (f"(same as {f.repeats}) " if f.repeats else "")
        + f.text
        + (f"\nWhy: {f.reason}" if f.reason else "")
        for f in findings
    )


def finding_note(finding: Finding, commit: str = "") -> str:
    """The answer to a finding. `commit` is the one that fixes it, if any."""
    why = f"\n\n**Why:** {finding.reason}"
    if finding.reproduced is False:
        note = (
            f"🤖 Review finding not reproduced.\n\n**What was tried:** {finding.tried}"
        )
    elif finding.kind in TICKET_KINDS:
        note = f"🤖 Review finding not fixed here: it goes to a new ticket.{why}"
    elif finding.kind == "minor":
        note = f"🤖 Review finding is right, but not fixed: it is minor.{why}"
    elif finding.kind not in WORKER_KINDS:
        note = f"🤖 Review finding discarded.{why}"
    elif commit:
        note = f"🤖 Fixed in {commit}."
    else:
        left = "unchecked" if finding.unchecked else "unfixed"
        note = f"🤖 Review finding left {left}: the run has no iterations left."
    # The thread of an inline comment already shows the finding
    return note if finding.comment_id else f"{note}\n\n---\n\n{finding.text}"


def pending_text(findings: list[Finding]) -> str:
    return "\n\n".join(f.text for f in findings)


def verdict_problems(
    findings: list[Finding], left: list[Finding], answer: Verdicts, *, first: bool
) -> str:
    """Why the answer is invalid. An empty text accepts it."""
    ids = {f.id for f in findings}
    answered = Counter(v.id for v in answer.verdicts)
    links = {
        v.id: v.repeats.number
        for v in answer.verdicts
        if v.repeats and v.repeats.review == "this"
    }

    def in_a_cycle(start: int) -> bool:
        seen: set[int] = set()
        number = links.get(start)
        while number is not None and number != start and number not in seen:
            seen.add(number)
            number = links.get(number)
        return number == start

    unknown_repeats = [
        v.id
        for v in answer.verdicts
        if v.repeats
        and (
            v.repeats.number not in ids
            if v.repeats.review == "this"
            else not 1 <= v.repeats.number <= len(left)
        )
    ]
    problems = {
        "Findings without a verdict": ids - answered.keys(),
        "Findings with more than one verdict": [
            number for number, times in answered.items() if times > 1
        ],
        "Verdicts for findings that do not exist": answered.keys() - ids,
        "Findings whose `repeats` has a number that does not exist": unknown_repeats,
        "Findings whose `repeats` points to itself or forms a cycle": [
            number for number in links if in_a_cycle(number)
        ],
        "Findings classed `minor` in the first review": [
            v.id for v in answer.verdicts if first and v.kind == "minor"
        ],
    }
    return " ".join(
        f"{problem}: {sorted(set(numbers))}."
        for problem, numbers in problems.items()
        if numbers
    )


def classified(
    findings: list[Finding], left: list[Finding], answer: Verdicts
) -> list[Finding]:
    """The findings with their class, from an answer without problems."""
    verdicts = {v.id: v for v in answer.verdicts}
    result: list[Finding] = []
    for finding in findings:
        verdict = verdicts[finding.id]
        while verdict.repeats and verdict.repeats.review == "this":
            verdict = verdicts[verdict.repeats.number]
        update: dict[str, object]
        if verdict.repeats is None:
            update = {"kind": verdict.kind, "reason": verdict.reason}
        else:
            # It stays without a fix for the same reason as the first time
            earlier = left[verdict.repeats.number - 1]
            update = {
                "kind": earlier.kind,
                "reason": earlier.reason,
                "reproduced": earlier.reproduced,
                "tried": earlier.tried,
                "repeated": True,
            }
        if verdict.id != finding.id:
            update["repeats"] = verdict.id
        result.append(finding.model_copy(update=update))
    return result


@dataclass(frozen=True)
class Factory:
    settings: Settings
    root: Path
    agent: Agent
    journal: Journal
    # Folder of the clones, one inside for each ticket
    clones: Path
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    check_sandbox: Callable[[], None] = require_sandbox

    # Helpers

    @property
    def roles(self) -> Roles:
        return Roles(self.settings, self.root, self.agent)

    def clone(self, ticket: str, repo: Path) -> Path:
        """The clone of the run for a repo, created the first time."""
        path = self.clones.resolve() / ticket / repo.name
        if not path.is_dir():
            Repo(repo).clone_to(path)
        return path

    def discard_clones(self, ticket: str) -> None:
        """Only once their work is in the repo of the user, or has none."""
        if (self.clones / ticket).exists():
            shutil.rmtree(self.clones / ticket)
        shutil.rmtree(scratch_folder(ticket), ignore_errors=True)

    def run_branch(self, state: State) -> RunBranch:
        home = Repo(Path(state.repo))
        return RunBranch(Repo(Path(state.clone)), state.base, state.branch, home)

    def publish(self, state: State, branch: RunBranch) -> None:
        if warning := branch.publish():
            log(warning)
            detail = sections(reason=warning)
            self.add_step(state, "Reviewer", "Local branch not moved", detail)
            self.journal.fact(state.ticket, "warning", reason=warning)

    def note_on_pr(
        self, state: State, findings: list[Finding], commit: str = ""
    ) -> None:
        """Answers each finding once, even when the step is repeated.

        An inline finding is answered in its thread, any other in a comment.
        With `commit`, the threads of the fixed findings are resolved too.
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
            body = finding_note(finding, commit)
            if (finding.comment_id, body.strip()) in posted:
                continue
            if finding.comment_id:
                repo.reply(number, finding.comment_id, body)
            else:
                repo.comment(state.pr_url, body)
        fixed = [
            f.comment_id
            for f in findings
            if commit and f.comment_id and f.for_worker and f.reproduced is not False
        ]
        if not fixed:
            return
        threads = repo.review_threads(number)
        for comment_id in fixed:
            if not (thread := threads.get(comment_id)):
                raise FactoryError(f"The comment {comment_id} has no thread.")
            if not thread["isResolved"]:
                repo.resolve(thread["id"])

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
        reading = self.clone(state.ticket, home)
        note, cost = state.note, 0.0
        if state.revising and not note:
            note = prompts.revision_note(
                [f.text for f in state.pending_findings if f.kind == "changes_spec"]
            )
        problems: list[str] = []
        for _ in range(ANSWER_ATTEMPTS):
            answer = self.roles.analyst_spec(
                state, reading, previous, "\n".join([note, *problems])
            )
            cost += answer.cost_usd
            spec = answer.value
            repo, clone = home, reading
            if spec.mode == "prototype":
                repo = self.roles.prototypes_repo()
                clone = self.clone(state.ticket, repo)
            prototypes = clone / self.settings.prototypes_dir
            problems = spec_problems(spec, clone, prototypes)
            if not state.requested_repo and spec.mode == "project":
                problems.append("The ticket names no repo: use prototype.")
            approved = state.spec if state.revising else None
            if approved and (spec.mode, spec.path) != (approved.mode, approved.path):
                problems.append("Keep the mode and the path of the previous spec.")
            if not problems:
                detail = spec_sections(spec, str(repo))
                self.add_step(state, "Spec", "Spec written", detail)
                # The checks run the commands as the user: new ones need their ok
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
                    "clone": str(clone),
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
        home = Repo(Path(state.repo))
        base, branch = Repo(Path(state.clone)).create_branch(state.ticket, home)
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
        pending = pending_text(state.pending_findings)
        why = state.feedback or pending or "First build of the spec."
        blocked = answer.value.blocked.strip()
        reports = {r.id: r for r in answer.value.reproductions}
        findings = [
            f.model_copy(update={"reproduced": r.reproduced, "tried": r.tried})
            if f.for_worker and f.unchecked and (r := reports.get(f.repeats or f.id))
            else f
            for f in state.findings
        ]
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
            "findings": [f.model_dump() for f in findings],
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
        branch = self.run_branch(state)
        unreported = [f.id for f in state.pending_findings if f.unchecked]
        # Every finding was checked and none of them needs a change
        nothing_to_fix = bool(state.findings) and not state.pending_findings
        if unreported:
            failure = f"Report in `reproductions` these findings: {unreported}"
        else:
            failure = run_checks(
                branch,
                state.folder,
                state.current_spec.commands,
                self.settings.command_timeout_minutes * 60,
                may_be_unchanged=nothing_to_fix,
            )
        self.record_verdict(state, "Checks", "Checks passed", "Checks failed", failure)
        unchanged = not failure and nothing_to_fix and not branch.staged_files()
        return {"feedback": failure, "unchanged": unchanged}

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
            self.note_on_pr(state, [f for f in state.findings if f.for_worker])
            branch.abandon(f"factory {state.ticket}")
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
        self.discard_clones(state.ticket)
        return {"outcome": "unresolved", "pr_url": url}

    def open_draft(self, state: State, branch: RunBranch) -> tuple[str, str]:
        """The URL of the draft, or why the work went to the stash instead."""
        spec, message = state.current_spec, f"factory {state.ticket}"
        if not (blocker := draft_blocker(branch)):
            try:
                branch.commit(spec.title)
            except FactoryError as error:
                blocker = str(error)
        if blocker:
            branch.abandon(message)
            return "", blocker
        self.publish(state, branch)
        body = pull_request_body(state.ticket, spec, state.feedback)
        url = branch.open_pull_request(spec.title, body, draft=True)
        self.journal.fact(state.ticket, "pull_request", url=url, draft=True)
        branch.abandon(message)
        return url, ""

    def deliver(self, state: State) -> Update:
        log("Delivery: opening the pull request")
        spec = state.current_spec
        branch = self.run_branch(state)
        reviewed = pr_agent_workflows(Path(state.clone))
        effort = state.effort if reviewed else ""
        body = pull_request_body(state.ticket, spec, effort=effort)
        branch.commit(spec.title)
        self.publish(state, branch)
        url = branch.open_pull_request(spec.title, body)
        why = f"{effort}: {state.effort_reason}" if effort else ""
        detail = sections(pull_request=url, review_effort=why)
        self.add_step(state, "Reviewer", "Pull request opened", detail, url)
        self.journal.fact(state.ticket, "pull_request", url=url, draft=False)
        return {"pr_url": url, "head": branch.head() if reviewed else ""}

    def await_review(self, state: State) -> Update:
        log("Review: waiting for PR Agent")
        findings = wait_for_review(
            Repo(Path(state.repo)),
            state.pr_url,
            state.head,
            pr_agent_workflows(Path(state.clone)),
            self.sleep,
            self.clock,
        )
        detail = sections(findings=findings_text(findings) or "No findings.")
        self.add_step(state, "Reviewer", "Review received", detail, state.pr_url)
        return {
            "findings": [f.model_dump() for f in findings],
            "reviews": state.reviews + 1,
        }

    def classify(self, state: State) -> Update:
        log("Reviewer: classifying the review")
        diff = self.run_branch(state).staged_diff()
        note, problems, cost = "", "", 0.0
        for _ in range(ANSWER_ATTEMPTS):
            answer = self.roles.reviewer_verdicts(state, diff, note)
            cost += answer.cost_usd
            problems = verdict_problems(
                state.findings, state.left, answer.value, first=state.first_review
            )
            if not problems:
                findings = classified(state.findings, state.left, answer.value)
                detail = sections(findings=findings_text(findings))
                title = "Review classified"
                self.add_step(state, "Reviewer", title, detail, state.pr_url)
                return {
                    "findings": [f.model_dump() for f in findings],
                    "cost_usd": cost,
                }
            refused = answer.value.model_dump_json(indent=2)
            detail = sections(reason=problems, refused_answer=refused)
            title = "Classification refused"
            self.add_step(state, "Reviewer", title, detail, state.pr_url)
            note = f"Your last answer was refused. {problems}"
        raise FactoryError(f"The reviewer did not classify every finding. {problems}")

    def apply_review(self, state: State) -> Update:
        """Answers the findings that the worker does not get."""
        others = [f for f in state.findings if not f.for_worker]
        self.note_on_pr(state, others)
        new = [f for f in others if not f.repeated and f.repeats is None]
        # Last, so that a repeated step does not ask for a ticket twice
        for finding in new:
            if finding.kind in TICKET_KINDS:
                self.journal.fact(
                    state.ticket,
                    "new_ticket",
                    finding=finding.text,
                    kind=finding.kind,
                    reason=finding.reason,
                    pr_url=state.pr_url,
                )
        left = [f.model_dump() for f in [*state.left, *new]]
        pending = state.pending_findings
        if state.iteration >= state.limit and pending:
            return {"left": left, "feedback": pending_text(pending)}
        revising = any(f.kind == "changes_spec" for f in pending)
        return {"left": left, "revising": revising, "note": ""}

    def push_fix(self, state: State) -> Update:
        log("Delivery: pushing the fix")
        branch = self.run_branch(state)
        branch.commit(f"Fix the review findings: {state.current_spec.title}")
        self.publish(state, branch)
        self.add_step(state, "Reviewer", "Fix pushed", url=state.pr_url)
        return {"head": branch.head()}

    def answer_fixes(self, state: State) -> Update:
        """Answers what the worker got, once its fix is pushed."""
        worked = [f for f in state.findings if f.for_worker]
        self.note_on_pr(state, worked, state.head)
        not_reproduced = [
            f for f in worked if f.reproduced is False and f.repeats is None
        ]
        return {"left": [f.model_dump() for f in [*state.left, *not_reproduced]]}

    def finish(self, state: State) -> Update:
        self.add_step(state, "Ready for Approval", "Ready to review", url=state.pr_url)
        self.discard_clones(state.ticket)
        return {"outcome": "delivered"}

    def abandon(self, state: State) -> Update:
        # Without its clone, a run has no work to keep
        if state.branch and Path(state.clone).is_dir():
            self.run_branch(state).abandon(f"factory {state.ticket}")
        # The stage that the run had reached
        stage = "Worker" if state.branch else "Spec"
        if state.pr_url:
            stage = "Reviewer"
        self.add_step(state, stage, "Run abandoned", url=state.pr_url)
        self.discard_clones(state.ticket)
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
    ) -> Literal["reviewer", "answer_fixes", "next_iteration", "unresolved"]:
        if state.feedback:
            return self.step_back(state)
        return "answer_fixes" if state.unchanged else "reviewer"

    def after_reviewer(
        self, state: State
    ) -> Literal["deliver", "push_fix", "next_iteration", "unresolved"]:
        if state.feedback:
            return self.step_back(state)
        return "push_fix" if state.pr_url else "deliver"

    def after_deliver(self, state: State) -> Literal["await_review", "finish"]:
        return "await_review" if state.head else "finish"

    def after_review(self, state: State) -> Literal["classify", "finish"]:
        return "classify" if state.findings else "finish"

    def after_apply(
        self, state: State
    ) -> Literal["next_iteration", "unresolved", "finish"]:
        return self.step_back(state) if state.pending_findings else "finish"

    def after_answers(self, state: State) -> Literal["await_review", "finish"]:
        # Only a pushed fix gets another review
        return "finish" if state.unchanged else "await_review"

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
        graph.add_node("classify", self.classify)
        graph.add_node("apply_review", self.apply_review)
        graph.add_node("push_fix", self.push_fix)
        graph.add_node("answer_fixes", self.answer_fixes)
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
        graph.add_edge("classify", "apply_review")
        graph.add_conditional_edges("apply_review", self.after_apply)
        graph.add_edge("push_fix", "answer_fixes")
        graph.add_conditional_edges("answer_fixes", self.after_answers)
        graph.add_edge("unresolved", END)
        graph.add_edge("finish", END)
        graph.add_edge("abandon", END)
        return graph.compile(checkpointer=checkpointer)
