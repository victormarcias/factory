import json
from pathlib import Path
from typing import Any

import pytest
from conftest import make_review

from factory.agent import build_arguments, parse_answer
from factory.checks import invalid_command, run_command
from factory.errors import FactoryError
from factory.git import Repo, RunBranch, secret_files
from factory.graph import review_feedback
from factory.models import WorkerReport
from factory.prompts import rules
from factory.sandbox import agent_environment
from factory.settings import ROOT, load_settings


def worker_options(domains: list[str] | None) -> tuple[list[str], dict[str, Any]]:
    folders = Path("/repo"), Path("/scratch")
    arguments = build_arguments(WorkerReport, "m", *folders, domains)
    found = next(a for a in arguments if a.startswith("--settings="))
    return arguments, json.loads(found.removeprefix("--settings="))


def test_readers_cannot_edit_or_run() -> None:
    arguments, settings = worker_options(None)
    assert "--tools=Read,Glob,Grep" in arguments
    assert settings["permissions"]["allow"] == ["Read", "Glob", "Grep"]
    assert "sandbox" not in settings


def test_the_worker_runs_any_command_but_only_inside_the_sandbox() -> None:
    arguments, settings = worker_options(["pypi.org"])
    assert "--tools=Read,Glob,Grep,Edit,Write,Bash" in arguments
    assert "--permission-mode=dontAsk" in arguments
    assert settings["sandbox"] == {
        "enabled": True,
        "autoAllowBashIfSandboxed": True,
        "allowUnsandboxedCommands": False,
        "failIfUnavailable": True,
        "filesystem": {
            "allowWrite": ["/repo", "/scratch"],
            "denyWrite": ["/repo/.git"],
        },
        "network": {"allowedDomains": ["pypi.org"]},
    }
    allowed, denied = settings["permissions"]["allow"], settings["permissions"]["deny"]
    assert allowed[3:] == ["Edit(//repo/**)", "Edit(//scratch/**)"]
    assert {"Edit(//repo/.git/**)", "Read(//**/.env)", "Read(~/.ssh/**)"} <= {*denied}


def test_an_agent_gets_only_the_listed_variables() -> None:
    secrets = {"GH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "BLUE_TEAPOT"}
    user = {"PATH": "/bin", "HOME": "/home", **dict.fromkeys(secrets, "x")}
    environment = agent_environment(user, Path("/scratch"))
    assert environment["PATH"] == "/bin"
    assert environment["HOME"] == "/home"
    assert environment["UV_CACHE_DIR"] == "/scratch/uv"
    assert not secrets & environment.keys()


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


@pytest.mark.parametrize("command", ["git rm note.txt", "gh pr merge"])
def test_git_and_gh_are_never_commands_of_a_spec(command: str) -> None:
    assert "belongs to the factory" in (invalid_command(command) or "")


def test_plain_commands_are_accepted() -> None:
    assert invalid_command("uv run pytest --cov=src") is None


def test_missing_and_slow_programs_are_failures(tmp_path: Path) -> None:
    assert "cannot start" in run_command("no-such-program", tmp_path, 5)
    assert "ran out of time" in run_command("sleep 5", tmp_path, 0.1)


def test_only_real_env_files_are_secrets() -> None:
    names = ["a/.env", ".env.local", ".env.example", "env.py"]
    assert secret_files(names) == ["a/.env", ".env.local"]


def test_only_an_empty_list_of_problems_approves() -> None:
    assert review_feedback(make_review()) == ""
    assert review_feedback(make_review("one", "two")) == "- one\n- two"


def test_a_call_sets_its_effort_only_when_asked() -> None:
    folders = Path("/repo"), Path("/scratch")
    plain = build_arguments(WorkerReport, "m", *folders, None)
    assert not any(a.startswith("--effort") for a in plain)
    assert "--effort=low" in build_arguments(WorkerReport, "m", *folders, None, "low")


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


def test_a_config_without_review_rounds_still_loads(tmp_path: Path) -> None:
    text = (ROOT / "config.example.toml").read_text()
    old = tmp_path / "config.toml"
    old.write_text(text.replace("max_review_rounds = 2\n", ""))
    assert "max_review_rounds" not in old.read_text()
    assert load_settings(old).max_review_rounds == 2


def test_the_example_config_is_valid(tmp_path: Path) -> None:
    assert load_settings(ROOT / "config.example.toml").max_iterations == 5
    assert "max_review_rounds = 2" in (ROOT / "config.example.toml").read_text()
    with pytest.raises(FactoryError, match=r"config\.example\.toml"):
        load_settings(tmp_path / "config.toml")
