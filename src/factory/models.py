"""What each role must return. The schemas are sent to the coding agent."""

import operator
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from factory.errors import FactoryError


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Option(Strict):
    answer: str = Field(min_length=1, description="Label of the button")
    effect: str = Field(min_length=1, description="What choosing it does")


class Question(Strict):
    question: str = Field(min_length=1)
    context: str = Field(
        min_length=1,
        description="What left it open and what changes with the answer",
    )
    options: list[Option] = Field(min_length=2)


class Spec(Strict):
    mode: Literal["prototype", "project"]
    title: str = Field(min_length=1, description="Pull request title, in English")
    summary: str = Field(
        min_length=1,
        description="What the change does, in English, in three lines at most",
    )
    criteria: list[str] = Field(
        min_length=1,
        description="Acceptance criteria, each one verifiable on its own",
    )
    path: str = Field(
        description="Folder where the commands run, relative to the repo root"
    )
    commands: list[str] = Field(
        min_length=1,
        description="Commands that must exit with 0, in order: tests, linter, build",
    )
    questions: list[Question] = Field(
        description="What the ticket leaves open and the user has to decide"
    )


class Reproduction(Strict):
    id: int = Field(description="Number of the finding")
    reproduced: bool = Field(description="The test failed, so the finding is right")
    tried: str = Field(min_length=1, description="What the test did, in English")


class WorkerReport(Strict):
    summary: str
    blocked: str = Field(
        default="",
        description="What stops the work and only the user can solve. "
        "Empty when nothing does",
    )
    reproductions: list[Reproduction] = Field(
        default_factory=list[Reproduction],
        description="One entry for each finding marked unconfirmed",
    )


class CriterionResult(Strict):
    met: bool
    evidence: str = Field(description="File and line, or what is missing")


class Review(Strict):
    results: list[CriterionResult] = Field(
        description="One result per criterion, in the order of the spec"
    )
    tests_weakened: bool = Field(
        description="A test was removed, skipped or loosened to make it pass"
    )
    problems: list[str] = Field(description="Bugs that block the approval")
    effort: Literal["low", "high"] = Field(
        description="How hard the automatic reviewer has to think"
    )
    effort_reason: str = Field(
        min_length=1, description="Why that effort, in one sentence"
    )


type Kind = Literal[
    "correct",
    "minor",
    "changes_spec",
    "architecture",
    "preexisting",
    "style",
    "false",
    "unconfirmed",
]
# The kinds that the worker gets, and the ones that go to a new ticket
WORKER_KINDS: frozenset[Kind] = frozenset({"correct", "changes_spec", "unconfirmed"})
TICKET_KINDS: frozenset[Kind] = frozenset({"architecture", "preexisting"})


class Repeat(Strict):
    """The finding about the same problem as the one of the verdict."""

    review: Literal["this", "earlier"] = Field(
        description="`this` for a finding of this review, `earlier` for one that "
        "an earlier review left without a fix"
    )
    number: int = Field(
        description="`id` of the finding of this review, or `number` of the earlier one"
    )


class Verdict(Strict):
    id: int = Field(description="Number of the finding")
    kind: Kind = Field(description="Class of the finding")
    reason: str = Field(
        min_length=1,
        description="Why it is of that class, in English, in three sentences at most",
    )
    repeats: Repeat | None = Field(
        default=None,
        description="The finding that this one repeats, if any",
    )


class Verdicts(Strict):
    verdicts: list[Verdict] = Field(description="One verdict per finding")


class Finding(Strict):
    """A finding of the PR Agent review."""

    id: int
    text: str
    # The inline comment that holds it. Empty for one of the main review.
    comment_id: int | None = None
    # Empty until the reviewer classifies it
    kind: Kind | None = None
    reason: str = ""
    # An earlier review already left it without a fix
    repeated: bool = False
    # The finding of the same review that this one repeats. It shares its fate.
    repeats: int | None = None
    # What the worker found out about an unconfirmed one. Empty until it reports.
    reproduced: bool | None = None
    tried: str = ""

    @property
    def for_worker(self) -> bool:
        """Its problem goes to the worker in this review."""
        return not self.repeated and self.kind in WORKER_KINDS

    @property
    def pending(self) -> bool:
        """The worker still has to fix or check it. A repeated one goes once."""
        return self.for_worker and self.repeats is None and self.reproduced is not False

    @property
    def unchecked(self) -> bool:
        return self.kind == "unconfirmed" and self.reproduced is None


class State(Strict):
    """What a run remembers. The nodes return plain values."""

    ticket: str
    request: str
    requested_repo: str | None
    repo: str = ""
    # The clone of the repo where the run works
    clone: str = ""
    base: str = ""
    # Empty until the factory creates it
    branch: str = ""
    spec: Spec | None = None
    note: str = ""
    # The pass of the whole flow. 0 before the first one.
    iteration: int = 0
    limit: int = 0
    # The working tree as the last iteration of the worker left it
    tree: str = ""
    # Why the last iteration was rejected. Empty means it passed.
    feedback: str = ""
    # What stops the worker. Empty while it can go on.
    blocked: str = ""
    # Effort of the PR Agent review, and why the reviewer chose it
    effort: str = ""
    effort_reason: str = ""
    decision: str = ""
    # A review finding sent the spec back to the analyst
    revising: bool = False
    outcome: str = ""
    pr_url: str = ""
    # Last commit pushed to a pull request that gets a review
    head: str = ""
    findings: list[Finding] = Field(default_factory=list[Finding])
    # Reviews of the pull request received so far
    reviews: int = 0
    # Findings of every review that stay without a fix, with why
    left: list[Finding] = Field(default_factory=list[Finding])
    # The last iteration passed without any change to push
    unchanged: bool = False
    # API list price of every agent call, added up
    cost_usd: Annotated[float, operator.add] = 0.0

    @property
    def current_spec(self) -> Spec:
        if self.spec is None:
            raise FactoryError("The run has no spec yet.")
        return self.spec

    @property
    def folder(self) -> Path:
        """Where the commands of the spec run."""
        return (Path(self.clone) / self.current_spec.path).resolve()

    @property
    def first_review(self) -> bool:
        """The only one in which every right finding is fixed."""
        return self.reviews <= 1

    @property
    def pending_findings(self) -> list[Finding]:
        return [f for f in self.findings if f.pending]
