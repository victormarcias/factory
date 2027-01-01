"""Local settings: the projects root and the gitignored config.toml."""

import os
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from factory.errors import FactoryError

ROOT = Path(__file__).resolve().parents[2]


class Models(BaseModel):
    model_config = ConfigDict(extra="forbid")

    analyst: str
    worker: str
    reviewer: str


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prototypes_repo: str
    prototypes_dir: str
    rules_file: str | None = None
    # Address of a ticket in the tracker, with {ticket} where its id goes
    ticket_url: str = ""
    max_iterations: int = Field(default=5, ge=1)
    # Rounds of Code Review that a run attends
    max_review_rounds: int = Field(default=2, ge=1)
    agent_timeout_minutes: int = Field(default=30, ge=1)
    command_timeout_minutes: int = Field(default=15, ge=1)
    # What the commands of the worker reach: the registries of npm and Python
    allowed_domains: tuple[str, ...] = (
        "registry.npmjs.org",
        "pypi.org",
        "files.pythonhosted.org",
    )
    models: Models


def projects_root() -> Path:
    value = os.environ.get("PROJECTS_ROOT")
    if not value:
        raise FactoryError("Set PROJECTS_ROOT to the folder that holds the repos.")
    return Path(value).resolve()


def find_repo(root: Path, name: str) -> Path:
    path = root / name
    if Path(name).name != name or not (path / ".git").exists():
        raise FactoryError(f"There is no repo named {name} in {root}.")
    return path


def load_settings(path: Path = ROOT / "config.toml") -> Settings:
    if not path.is_file():
        raise FactoryError(
            f"Missing {path}. Copy config.example.toml there and fill it in."
        )
    try:
        return Settings.model_validate(tomllib.loads(path.read_text()))
    except (tomllib.TOMLDecodeError, ValidationError) as error:
        raise FactoryError(f"Invalid {path}: {error}") from error
