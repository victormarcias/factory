"""What each role must return. The schemas are sent to the coding agent."""

import operator
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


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
    questions: list[str] = Field(
        description="What the ticket leaves open and the user has to decide"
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
    rounds: int = 0
    limit: int = 0
    # Why the last round was rejected. Empty means it passed.
    feedback: str = ""
    decision: str = ""
    outcome: str = ""
    pr_url: str = ""
    # API list price of every agent call, added up
    cost_usd: Annotated[float, operator.add] = 0.0
