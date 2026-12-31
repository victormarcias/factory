import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from tempfile import gettempdir
from typing import Any

import pytest
from conftest import make_review, make_spec

from factory.agent import CliAgent, build_arguments, parse_answer
from factory.checks import invalid_command, run_command
from factory.errors import FactoryError
from factory.git import Repo, RunBranch, secret_files
from factory.graph import review_feedback
from factory.models import WorkerReport
from factory.process import Result
from factory.prompts import rules
from factory.sandbox import (
    AGENT_VARIABLES,
    Sandbox,
    make_scratch,
    read_rules,
    require_sandbox,
    scratch_folder,
    secret_paths,
)
from factory.settings import ROOT, load_settings

SANDBOX = Sandbox(Path("/clone"), Path("/scratch"), ("pypi.org",))


def arguments_of(sandbox: Sandbox | None) -> tuple[list[str], dict[str, Any]]:
    arguments = build_arguments(WorkerReport, "m", Path("/clone"), sandbox)
    found = next(a for a in arguments if a.startswith("--settings="))
    return arguments, json.loads(found.removeprefix("--settings="))


def tools_of(arguments: list[str]) -> list[str]:
    tools = next(a for a in arguments if a.startswith("--tools="))
    return tools.removeprefix("--tools=").split(",")


def test_readers_cannot_edit_or_run() -> None:
    arguments, settings = arguments_of(None)
    assert tools_of(arguments) == ["Read", "Glob", "Grep"]
    assert settings["permissions"]["allow"] == ["Read", "Glob", "Grep"]
    assert "sandbox" not in settings


def test_the_worker_runs_any_command_inside_the_sandbox() -> None:
    arguments, settings = arguments_of(SANDBOX)
    assert tools_of(arguments)[3:] == ["Edit", "Write", "Bash"]
    assert "--restricted" in arguments
    assert "--permission-mode=dontAsk" in arguments
    sandbox = settings["sandbox"]
    assert sandbox["enabled"]
    assert sandbox["autoAllowBashIfSandboxed"]
    assert sandbox["failIfUnavailable"]
    assert not sandbox["allowUnsandboxedCommands"]
    assert sandbox["network"] == {"allowedDomains": ["pypi.org"]}
    assert sandbox["filesystem"]["allowWrite"] == ["/clone", "/scratch"]
    assert sandbox["filesystem"]["denyWrite"] == ["/clone/.git"]
    # No list of commands
    rules = settings["permissions"]["allow"] + settings["permissions"]["deny"]
    assert not [rule for rule in rules if rule.startswith("Bash")]


def test_the_file_tools_only_edit_the_clone_and_the_temporary_folder() -> None:
    _, settings = arguments_of(SANDBOX)
    allowed = settings["permissions"]["allow"]
    assert allowed[3:] == ["Edit(//clone/**)", "Edit(//scratch/**)"]
    assert "Edit(//clone/.git/**)" in settings["permissions"]["deny"]


def test_the_worker_reads_no_secret() -> None:
    _, settings = arguments_of(SANDBOX)
    denied = settings["permissions"]["deny"]
    for name in ("//**/.env", "//**/.cv-secret", "~/.ssh/**", "~/.aws/**"):
        assert f"Read({name})" in denied
    assert {"~/.ssh", "~/.aws", "~/.gnupg", "~/.config/gh"} <= set(
        settings["sandbox"]["filesystem"]["denyRead"]
    )
    moved = secret_paths({"GH_CONFIG_DIR": "/gh", "XDG_CONFIG_HOME": "/config"})
    assert {"/gh", "/config/gh"} <= set(moved)
    assert "Read(//gh/**)" in read_rules({"GH_CONFIG_DIR": "/gh"})


@pytest.mark.parametrize("sandboxed", [False, True])
def test_an_agent_gets_only_the_listed_variables(
    sandboxed: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = {
        "PATH": "/bin",
        "HOME": "/home/test",
        "CLAUDE_CODE_OAUTH_TOKEN": "session",
    }
    dropped = (
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "HOMEBREW_GITHUB_API_TOKEN",
        "SSH_AUTH_SOCK",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "NPM_TOKEN",
        "DATABASE_URL",
        "BLUE_TEAPOT",
    )
    for name, value in kept.items():
        monkeypatch.setenv(name, value)
    for name in dropped:
        monkeypatch.setenv(name, "secret")
    received: dict[str, str] = {}

    def fake_run(
        arguments: Sequence[str],
        folder: Path,
        *,
        text: str,
        timeout: float,
        environment: Mapping[str, str],
    ) -> Result:
        received.update(environment)
        answer = {"structured_output": {"summary": "Done"}}
        return Result(0, json.dumps(answer), "")

    monkeypatch.setattr("factory.agent.run", fake_run)
    sandbox = Sandbox(tmp_path, tmp_path / "base" / "DEV-1", ())
    CliAgent(timeout=1)(
        "Work",
        WorkerReport,
        model="m",
        folder=tmp_path,
        repo=tmp_path,
        sandbox=sandbox if sandboxed else None,
    )

    assert kept.items() <= received.items()
    assert not set(dropped) & received.keys()
    added = set(sandbox.environment()) if sandboxed else set[str]()
    assert received.keys() <= AGENT_VARIABLES | added
    assert added <= received.keys()


def test_the_temporary_folder_of_a_run_is_private(tmp_path: Path) -> None:
    folder = tmp_path / "base" / "DEV-1"
    make_scratch(folder)
    make_scratch(folder)
    assert folder.is_dir()
    assert folder.parent.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("taken", ["open", "link", "foreign"])
def test_a_temporary_folder_that_others_reach_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, taken: str
) -> None:
    base = tmp_path / "base"
    if taken == "link":
        (tmp_path / "target").mkdir(mode=0o700)
        base.symlink_to(tmp_path / "target")
    else:
        base.mkdir(mode=0o700)
    if taken == "open":
        base.chmod(0o777)
    if taken == "foreign":
        other = os.getuid() + 1
        monkeypatch.setattr(os, "getuid", lambda: other)

    with pytest.raises(FactoryError, match="not a private folder"):
        make_scratch(base / "DEV-1")
    assert not (base / "DEV-1").exists()


def test_the_caches_are_in_the_temporary_folder() -> None:
    environment = SANDBOX.environment()
    names = {"UV_CACHE_DIR", "npm_config_cache", "PIP_CACHE_DIR"}
    assert names <= environment.keys()
    assert all(environment[name].startswith("/scratch/") for name in names)
    assert scratch_folder("DEV-1").is_relative_to(Path(gettempdir()).resolve())


@pytest.mark.parametrize(
    ("system", "programs", "message"),
    [
        ("Windows", [], "not available on Windows"),
        ("Darwin", ["no-such-program"], "cannot start"),
        ("Darwin", ["false"], "false failed"),
    ],
)
def test_an_unavailable_sandbox_says_why(
    monkeypatch: pytest.MonkeyPatch, system: str, programs: list[str], message: str
) -> None:
    probes = {"Darwin": tuple((program,) for program in programs)}
    monkeypatch.setattr("platform.system", lambda: system)
    monkeypatch.setattr("factory.sandbox.PROBES", probes)
    with pytest.raises(FactoryError, match=message):
        require_sandbox()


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


def test_a_review_must_cover_every_criterion() -> None:
    spec = make_spec(criteria=["one", "two"])
    assert "did not cover" in review_feedback(make_review(), spec)


def test_the_factory_only_pushes_its_own_branches(tmp_path: Path) -> None:
    with pytest.raises(FactoryError, match="not a branch of the factory"):
        RunBranch(Repo(tmp_path), "main", "main", Repo(tmp_path)).publish()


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
