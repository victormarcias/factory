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


class WorkerReport(Strict):
    summary: str
    blocked: str = Field(
        default="",
        description="What stops the work and only the user can solve. "
        "Empty when nothing does",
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


class Score(Strict):
    id: int = Field(description="Number of the finding")
    score: int = Field(ge=1, le=10, description="Severity of the finding")
    changes_spec: bool = Field(
        description="Fixing the finding changes the approved spec"
    )
    reason: str = Field(
        min_length=1,
        description="Why it gets that score, in English, in three sentences at most",
    )


class Scores(Strict):
    scores: list[Score] = Field(description="One score per finding")


class Finding(Strict):
    """A finding of the PR Agent review."""

    id: int
    text: str
    # The inline comment that holds it. Empty for one of the main review.
    comment_id: int | None = None
    # Empty until the reviewer scores it
    score: int | None = None
    changes_spec: bool = False
    reason: str = ""
    # Whether the worker fixes it. Empty until it has a score.
    accepted: bool | None = None


class State(Strict):
    """What a run remembers. The nodes return plain values."""

    ticket: str
    request: str
    requested_repo: str | None
    repo: str = ""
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
        return (Path(self.repo) / self.current_spec.path).resolve()

    @property
    def accepted_findings(self) -> list[str]:
        return [f.text for f in self.findings if f.accepted]
