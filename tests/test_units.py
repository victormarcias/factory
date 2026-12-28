import json
from pathlib import Path

import pytest
from conftest import make_review, make_spec

from factory.agent import build_arguments, parse_answer
from factory.checks import invalid_command, run_command
from factory.errors import FactoryError
from factory.git import Repo, RunBranch, secret_files
from factory.graph import review_feedback
from factory.models import WorkerReport
from factory.prompts import rules
from factory.settings import ROOT, load_settings


def permissions(commands: list[str] | None) -> tuple[list[str], list[str]]:
    arguments = build_arguments(WorkerReport, "m", Path("/repo"), commands)
    found = next(a for a in arguments if a.startswith("--settings="))
    allowed = json.loads(found.removeprefix("--settings="))["permissions"]["allow"]
    tools = next(a for a in arguments if a.startswith("--tools="))
    return allowed, tools.removeprefix("--tools=").split(",")


def test_readers_cannot_edit_or_run() -> None:
    allowed, tools = permissions(None)
    assert tools == ["Read", "Glob", "Grep"]
    assert allowed == tools


def test_the_worker_only_runs_the_commands_of_the_spec() -> None:
    allowed, _ = permissions(["uv run pytest"])
    shell = [rule for rule in allowed if rule.startswith("Bash")]
    assert shell == ["Bash(uv run pytest)", "Bash(uv run pytest *)"]


@pytest.mark.parametrize(
    "output",
    [
        "Not logged in",
        "[]",
        json.dumps({"is_error": True, "result": "limit"}),
        json.dumps({"structured_output": {"other": 1}}),
    ],
)
def test_a_bad_answer_stops_the_run(output: str) -> None:
    with pytest.raises(FactoryError):
        parse_answer(output, "", WorkerReport)


def test_a_good_answer_is_read_with_its_cost() -> None:
    data = {"structured_output": {"summary": "done"}, "total_cost_usd": 0.25}
    answer = parse_answer(json.dumps(data), "", WorkerReport)
    assert answer.value.summary == "done"
    assert answer.cost_usd == 0.25


@pytest.mark.parametrize(
    "command", ["", "a | b", "a && b", "echo $HOME", "git push", "echo 'x"]
)
def test_unsafe_commands_are_refused(command: str) -> None:
    assert invalid_command(command) is not None


def test_plain_commands_are_accepted() -> None:
    assert invalid_command("uv run pytest --cov=src") is None


def test_missing_and_slow_programs_are_failures(tmp_path: Path) -> None:
    assert "cannot start" in run_command("no-such-program", tmp_path, 5)
    assert "ran out of time" in run_command("sleep 5", tmp_path, 0.1)


def test_only_real_env_files_are_secrets() -> None:
    names = ["a/.env", ".env.local", ".env.example", "env.py"]
    assert secret_files(names) == ["a/.env", ".env.local"]


def test_a_review_must_cover_every_criterion() -> None:
    spec = make_spec(criteria=["one", "two"])
    assert "did not cover" in review_feedback(make_review(), spec)


def test_the_factory_only_pushes_its_own_branches(tmp_path: Path) -> None:
    with pytest.raises(FactoryError, match="not a branch of the factory"):
        RunBranch(Repo(tmp_path), "main", "main").push()


def test_rules_join_the_shared_and_repo_files(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("repo rule")
    shared = tmp_path / "shared.md"
    shared.write_text("shared rule")
    text = rules(tmp_path, tmp_path, shared)
    assert text.index("shared rule") < text.index("repo rule")
    assert text.count("repo rule") == 1
    with pytest.raises(FactoryError, match="does not exist"):
        rules(tmp_path, tmp_path, tmp_path / "missing.md")


def test_the_example_config_is_valid(tmp_path: Path) -> None:
    assert load_settings(ROOT / "config.example.toml").max_iterations == 5
    with pytest.raises(FactoryError, match=r"config\.example\.toml"):
        load_settings(tmp_path / "config.toml")
