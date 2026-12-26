import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel

from factory.agent import Answer
from factory.graph import Factory
from factory.models import CriterionResult, Review, Spec, WorkerReport
from factory.runs import Runs
from factory.settings import Models, Settings


def git(folder: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=folder, check=True, capture_output=True, text=True
    ).stdout.strip()


def make_spec(**changes: object) -> Spec:
    values: dict[str, object] = {
        "mode": "project",
        "title": "Add the note",
        "summary": "Adds a note.",
        "criteria": ["note.txt says ok"],
        "path": ".",
        "commands": ["grep -q ok note.txt"],
        "questions": [],
    }
    return Spec.model_validate({**values, **changes})


def make_review(*, met: bool = True, weakened: bool = False) -> Review:
    result = CriterionResult(met=met, evidence="note.txt:1")
    return Review(results=[result], tests_weakened=weakened, problems=[])


@dataclass
class FakeAgent:
    """Answers from lists, and writes the next text as the worker."""

    specs: list[Spec] = field(default_factory=lambda: [make_spec()])
    texts: list[str] = field(default_factory=lambda: ["ok"])
    reviews: list[Review] = field(default_factory=lambda: [make_review()])
    calls: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    def __call__[T: BaseModel](
        self,
        prompt: str,
        schema: type[T],
        *,
        model: str,
        folder: Path,
        repo: Path,
        commands: Sequence[str] | None = None,
    ) -> Answer[T]:
        self.calls.append((model, prompt))
        value: BaseModel
        if model == "po":
            value = self.specs.pop(0)
        elif model == "worker":
            (folder / "note.txt").write_text(self.texts.pop(0))
            value = WorkerReport(summary="done")
        else:
            value = self.reviews.pop(0)
        return Answer(schema.model_validate(value.model_dump()), 0.5)

    def count(self, model: str) -> int:
        return sum(1 for name, _ in self.calls if name == model)


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Two repos with a remote each, and a gh that only records its calls."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
    (tmp_path / "gitconfig").write_text("[user]\nname = Test\nemail = test@example.com")
    for name in ("app", "lab"):
        remote, repo = tmp_path / f"{name}.git", tmp_path / name
        git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
        git(tmp_path, "init", "-q", "-b", "main", str(repo))
        (repo / "README.md").write_text(name)
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "First")
        git(repo, "remote", "add", "origin", str(remote))
        git(repo, "push", "-q", "-u", "origin", "main")
    programs = tmp_path / "bin"
    programs.mkdir()
    gh = programs / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{tmp_path}/gh.log"\n'
        '[ "$2" = list ] && echo "[]" || echo https://example.com/pr/1\n'
    )
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", str(programs), prepend=":")
    return tmp_path


@pytest.fixture
def make_runs(root: Path) -> Callable[..., Runs]:
    def make(agent: FakeAgent, max_rounds: int = 5) -> Runs:
        settings = Settings(
            prototypes_repo="lab",
            prototypes_dir="prototypes",
            max_rounds=max_rounds,
            models=Models(po="po", worker="worker", qa="qa"),
        )
        return Runs(Factory(settings, root, agent), InMemorySaver())

    return make
