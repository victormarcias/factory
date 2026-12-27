"""What each role must return. The schemas are sent to the coding agent."""

import operator
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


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


# What the coding agent and the browser can show
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")


class UiCheck(Strict):
    """How the screen of a change to the UI is checked."""

    commands: list[str] = Field(
        min_length=1,
        description="Commands that take the screenshot of the demo with test data",
    )
    image: str = Field(
        min_length=1,
        description="Image file that the commands leave, relative to path",
    )
    before: bool = Field(description="The screen can be captured before the change")
    reference: str | None = Field(
        default=None, description="Name of the image of the ticket, if it has one"
    )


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
    ui: UiCheck | None = Field(
        default=None, description="Only for a change that touches the UI"
    )


class WorkerReport(Strict):
    summary: str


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
    screen_differences: list[str] = Field(
        default_factory=list[str],
        description="What makes the screenshot comparison fail",
    )


class Score(Strict):
    id: int = Field(description="Number of the finding")
    score: int = Field(ge=1, le=10, description="Severity of the finding")
    changes_spec: bool = Field(
        description="Fixing the finding changes the approved spec"
    )


class Scores(Strict):
    scores: list[Score] = Field(description="One score per finding")


# The security row of the review, the label of a suggestion and the title of
# a finding posted on its line
SECURITY = re.compile(
    r"^Security concerns:|\[security\b|^\*\*[^*\n]*security[^*\n]*\*\*",
    re.MULTILINE | re.IGNORECASE,
)


class Finding(Strict):
    """A finding of the PR Agent review."""

    id: int
    text: str
    # Empty until the PO scores it
    score: int | None = None
    changes_spec: bool = False
    # Whether the worker fixes it. Empty until that is decided.
    accepted: bool | None = None

    @property
    def about_security(self) -> bool:
        return SECURITY.search(self.text) is not None


class State(Strict):
    """What a run remembers. The nodes return plain values."""

    ticket: str
    request: str
    requested_repo: str | None
    # Names of the images of the ticket, kept in the folder of the run
    images: list[str] = Field(default_factory=list[str])
    repo: str = ""
    base: str = ""
    # Empty until the factory creates it
    branch: str = ""
    spec: Spec | None = None
    note: str = ""
    rounds: int = 0
    limit: int = 0
    # The working tree as the last round of the worker left it
    tree: str = ""
    # Why the last round was rejected. Empty means it passed.
    feedback: str = ""
    decision: str = ""
    outcome: str = ""
    pr_url: str = ""
    # Last commit pushed to a pull request that gets a review
    head: str = ""
    # Fixes of the review already pushed
    fixes: int = 0
    findings: list[Finding] = Field(default_factory=list[Finding])
    # API list price of every agent call, added up
    cost_usd: Annotated[float, operator.add] = 0.0
