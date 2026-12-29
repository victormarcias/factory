import json
import shlex
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel

from factory.agent import Answer, Script
from factory.graph import Factory
from factory.journal import Journal
from factory.models import (
    CriterionResult,
    Kind,
    RepoCommand,
    Reproduction,
    Review,
    Spec,
    SuiteReport,
    Verdict,
    Verdicts,
    WorkerReport,
)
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


def make_review(
    *, met: bool = True, weakened: bool = False, criteria: int = 1
) -> Review:
    result = CriterionResult(met=met, evidence="note.txt:1")
    return Review(
        results=[result] * criteria,
        tests_weakened=weakened,
        problems=[],
        effort="high",
        effort_reason="It is delicate.",
    )


def make_verdicts(*kinds: Kind, repeats: dict[int, int] | None = None) -> Verdicts:
    """`repeats` maps a finding to the earlier one that it repeats."""
    return Verdicts(
        verdicts=[
            Verdict(
                id=number,
                kind=kind,
                reason=f"Reason {number}",
                repeats=(repeats or {}).get(number),
            )
            for number, kind in enumerate(kinds, 1)
        ]
    )


def guide(*findings: str, security: str = "") -> str:
    """The main review, as PR Agent writes it."""
    concern = (
        f"<strong>Security concerns</strong><br><br>\n\n{security}"
        if security
        else "<strong>No security concerns identified</strong>"
    )
    entries = "".join(
        "<details><summary><a href='https://example.com'>"
        f"<strong>{name}</strong></a>\n\nAbout {name}\n</summary>\n\n"
        "```python\n<strong></td></tr>\n```\n\n</details>\n\n"
        for name in findings
    )
    focus = (
        f"<strong>Recommended focus areas for review</strong><br><br>\n\n{entries}"
        if findings
        else "<strong>No major issues detected</strong>"
    )
    return (
        "## PR Reviewer Guide 🔍\n\n<table>\n"
        f"<tr><td>🔒&nbsp;{concern}</td></tr>\n"
        f"<tr><td>⚡&nbsp;{focus}</td></tr>\n</table>"
    )


@dataclass
class FakeClock:
    """Time only passes when something sleeps."""

    now: float = 0

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def time(self) -> float:
        return self.now


# A gh that records its calls and plays the reviews of reviews.json: one for
# each new commit that the factory asks about.
FAKE_GH = """
import json, subprocess, sys
from pathlib import Path

root = Path(ROOT)
arguments = sys.argv[1:]
with (root / "gh.log").open("a") as log:
    print(*arguments, file=log)


def load(name):
    path = root / name
    return json.loads(path.read_text()) if path.exists() else []


def comment(body, when, kind="Bot", **more):
    return {"user": {"type": kind}, "body": body, "updated_at": when, **more}


def when(index):
    return f"2026-01-0{index + 1}T00:00:00Z"


reviews, seen, posted = load("reviews.json"), load("seen.json"), load("posted.json")
replies = load("replies.json")

def inline_comments():
    return [
        comment(
            f"**Suggestion:** {text}",
            when(index),
            id=100 * (index + 1) + number,
            path="note.txt",
            original_line=1,
            original_commit_id=commit,
        )
        for index, (commit, review) in enumerate(zip(seen, reviews))
        for number, text in enumerate(review.get("inline", []))
    ]


def pushed():
    command = ["git", "--git-dir", str(root / "app.git"), "rev-parse"]
    command.append("feature/dev-1")
    return subprocess.run(command, capture_output=True, text=True).stdout.strip()


if arguments[:2] == ["api", "graphql"]:
    resolved = load("resolved.json")
    query = arguments[-1]
    if query.startswith("--raw-field=query=mutation"):
        fail = root / "fail_resolve"
        if fail.exists():
            fail.unlink()
            sys.exit("Cannot resolve")
        resolved.append(arguments[2].removeprefix("--raw-field=thread="))
        (root / "resolved.json").write_text(json.dumps(resolved))
        print("{}")
    else:
        nodes = [
            {
                "id": f"T{c['id']}",
                "isResolved": f"T{c['id']}" in resolved,
                "comments": {"nodes": [{"databaseId": c["id"]}]},
            }
            for c in inline_comments()
        ]
        page = {"repository": {"pullRequest": {"reviewThreads": {"nodes": nodes}}}}
        print(json.dumps([{"data": page}]))
elif arguments[:2] == ["pr", "list"]:
    print("[]")
elif arguments[:2] == ["pr", "create"]:
    print("https://example.com/pr/1")
elif arguments[:2] == ["pr", "comment"]:
    fail = root / "fail_comment"
    if fail.exists():
        fail.unlink()
        sys.exit("Cannot comment")
    posted.append(comment(arguments[3].removeprefix("--body="), when(0), "User"))
    (root / "posted.json").write_text(json.dumps(posted))
elif arguments[1].endswith("/replies"):
    thread = int(arguments[1].split("/")[-2])
    body = arguments[2].removeprefix("--raw-field=body=")
    more = {"in_reply_to_id": thread, "pushed": pushed()}
    replies.append(comment(body, when(0), "User", **more))
    (root / "replies.json").write_text(json.dumps(replies))
elif arguments[:2] == ["run", "list"]:
    commit = next(a for a in arguments if a.startswith("--commit="))[9:]
    if commit not in seen:
        seen.append(commit)
        (root / "seen.json").write_text(json.dumps(seen))
    index = seen.index(commit)
    review = reviews[index] if index < len(reviews) else {"conclusion": None}
    run = {
        "status": "completed",
        "conclusion": review.get("conclusion", "success"),
        "createdAt": when(index),
    }
    print(json.dumps([run] if run["conclusion"] else []))
else:
    inline = "/pulls/" in arguments[-1]
    found = replies + inline_comments() if inline else list(posted)
    for index, (commit, review) in enumerate(zip(seen, reviews)):
        if not inline and "guide" in review:
            found.append(comment(review["guide"], when(index)))
            found.append(comment(review["guide"] + " person", when(index), "User"))
    print(json.dumps([found]))
"""


def set_reviews(root: Path, *reviews: dict[str, object]) -> None:
    (root / "reviews.json").write_text(json.dumps(reviews))


def add_pr_agent(root: Path) -> None:
    repo = root / "app"
    workflows = repo / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "review.yml").write_text("  - uses: the-pr-agent/pr-agent@v1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "Review")
    git(repo, "push", "-q")


@dataclass
class FakeAgent:
    """Answers from lists, and writes the next text as the worker."""

    specs: list[Spec] = field(default_factory=lambda: [make_spec()])
    texts: list[str] = field(default_factory=lambda: ["ok"])
    reviews: list[Review] = field(default_factory=lambda: [make_review()])
    calls: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    verdicts: list[Verdicts] = field(default_factory=list[Verdicts])
    # What each call of the worker reports, while there are any left
    reports: list[list[Reproduction]] = field(default_factory=list[list[Reproduction]])
    # What blocks each call of the worker, while there are any left
    blocks: list[str] = field(default_factory=list[str])
    # The schema and the commands of each call
    permissions: list[tuple[str, list[str] | None]] = field(
        default_factory=list[tuple[str, list[str] | None]]
    )
    # Whether the worker writes the note, and the other files it writes
    writes: bool = True
    files: dict[str, str] = field(default_factory=dict[str, str])
    # The tracked files that the worker deletes with `git rm`
    removes: list[str] = field(default_factory=list[str])
    # The test commands of the repo, which the tester finds and runs
    suite: list[str] = field(default_factory=list[str])
    # What each call of the tester reports without running, while there are any
    skips: list[list[str]] = field(default_factory=list[list[str]])
    # The prompt and folder of each call of the tester, apart from `calls`
    testing: list[tuple[str, Path]] = field(default_factory=list[tuple[str, Path]])
    tester_cost: float = 0.0

    def tester(self, prompt: str, folder: Path, script: Script) -> SuiteReport:
        """Runs the real script, as the tester does."""
        self.testing.append((prompt, folder))
        skipped = self.skips.pop(0) if self.skips else []
        for command in self.suite:
            if command not in skipped:
                words = [*shlex.split(script.command), ".", command]
                subprocess.run(words, check=False, cwd=folder, capture_output=True)
        found = dict.fromkeys([*self.suite, *skipped])
        return SuiteReport(
            commands=[RepoCommand(folder=".", command=c) for c in found],
            # It always claims success: only the record counts
            passed=True,
            summary="done",
        )

    def __call__[T: BaseModel](
        self,
        prompt: str,
        schema: type[T],
        *,
        model: str,
        folder: Path,
        repo: Path,
        commands: Sequence[str] | None = None,
        script: Script | None = None,
    ) -> Answer[T]:
        if schema is SuiteReport:
            assert script
            assert model == "tester"
            report = self.tester(prompt, folder, script)
            return Answer(schema.model_validate(report.model_dump()), self.tester_cost)
        self.calls.append((model, prompt))
        granted = None if commands is None else list(commands)
        self.permissions.append((schema.__name__, granted))
        value: BaseModel
        if schema is Verdicts:
            value = self.verdicts.pop(0)
        elif model == "analyst":
            value = self.specs.pop(0)
        elif model == "worker":
            if self.writes:
                (folder / "note.txt").write_text(self.texts.pop(0))
            for name, text in self.files.items():
                (folder / name).write_text(text)
            for name in self.removes:
                git(folder, "rm", "-q", name)
            blocked = self.blocks.pop(0) if self.blocks else ""
            reports = self.reports.pop(0) if self.reports else []
            value = WorkerReport(summary="done", blocked=blocked, reproductions=reports)
        else:
            value = self.reviews.pop(0)
        return Answer(schema.model_validate(value.model_dump()), 0.5)

    def count(self, model: str) -> int:
        return sum(1 for name, _ in self.calls if name == model)


@pytest.fixture(autouse=True)
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The addresses that a run opens, in place of the browser."""
    urls: list[str] = []
    monkeypatch.setattr("webbrowser.open", urls.append)
    return urls


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Two repos with a remote each, and a fake gh."""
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
    script = FAKE_GH.replace("ROOT", repr(str(tmp_path)))
    gh.write_text(f"#!{sys.executable}\n{script}")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", str(programs), prepend=":")
    return tmp_path


@pytest.fixture
def make_runs(root: Path) -> Callable[..., Runs]:
    def make(agent: FakeAgent, max_iterations: int = 5) -> Runs:
        settings = Settings(
            prototypes_repo="lab",
            prototypes_dir="prototypes",
            max_iterations=max_iterations,
            models=Models(
                analyst="analyst",
                worker="worker",
                reviewer="reviewer",
                tester="tester",
            ),
        )
        clock = FakeClock()
        journal = Journal(root / "journal.sqlite")
        factory = Factory(settings, root, agent, journal, clock.sleep, clock.time)
        return Runs(factory, InMemorySaver())

    return make
