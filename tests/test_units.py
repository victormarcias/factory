import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import FakeAgent, make_review, make_spec

from factory.agent import build_arguments, parse_answer
from factory.checks import invalid_command, run_command
from factory.errors import FactoryError
from factory.git import Repo, RunBranch, secret_files
from factory.graph import review_feedback
from factory.models import State, Verdicts, WorkerReport
from factory.permissions import approves, server_config
from factory.prompts import ANALYST, rules
from factory.roles import Roles
from factory.sandbox import agent_environment
from factory.settings import ROOT, Models, load_settings


def worker_options(
    domains: list[str] | None, *, skills: bool = False
) -> tuple[list[str], dict[str, Any]]:
    folders = Path("/repo"), Path("/scratch")
    arguments = build_arguments(WorkerReport, "m", *folders, domains, skills=skills)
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


def test_the_skills_permission_only_adds_the_handler() -> None:
    arguments, settings = worker_options(["pypi.org"])
    granted, granted_settings = worker_options(["pypi.org"], skills=True)
    assert granted_settings == settings
    assert [a for a in arguments if a not in granted] == ["--permission-mode=dontAsk"]
    mode, tool, config = [a for a in granted if a not in arguments]
    assert mode == "--permission-mode=manual"
    assert tool == "--permission-prompt-tool=mcp__factory__approve"
    servers = json.loads(config.removeprefix("--mcp-config="))
    assert servers == server_config(Path("/repo"))
    assert "--strict-mcp-config" in granted
    # A call that only reads never gets it
    assert worker_options(None, skills=True) == worker_options(None)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / ".claude" / "skills" / "demo").mkdir(parents=True)
    (repo / ".git").mkdir()
    (tmp_path / "other").mkdir()
    return repo


@pytest.mark.parametrize("tool", ["Edit", "Write"])
@pytest.mark.parametrize(
    "name",
    [".claude/skills/demo/SKILL.md", ".claude/skills/new/deep/file.txt"],
)
def test_the_handler_approves_edits_of_the_skills(
    repo: Path, tool: str, name: str
) -> None:
    assert approves(repo, tool, str(repo / name))


@pytest.mark.parametrize(
    ("tool", "name"),
    [
        ("Bash", ".claude/skills/demo/SKILL.md"),
        ("NotebookEdit", ".claude/skills/demo/SKILL.md"),
        ("Read", ".claude/skills/demo/SKILL.md"),
        ("Write", ".claude/settings.json"),
        ("Write", ".claude/skills-other/file"),
        ("Write", ".git/config"),
        ("Write", "../other/file"),
        ("Write", ".claude/skills/../settings.json"),
        ("Write", ".claude/skills/demo/../../../../other/file"),
    ],
)
def test_the_handler_approves_nothing_else(repo: Path, tool: str, name: str) -> None:
    assert not approves(repo, tool, f"{repo}/{name}")


def test_the_handler_needs_an_absolute_path(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # From the repo, only the guard tells the relative path from an approved one
    monkeypatch.chdir(repo)
    assert not approves(repo, "Write", ".claude/skills/demo/SKILL.md")
    assert not approves(repo, "Write", None)


def test_the_handler_follows_the_links(repo: Path) -> None:
    skills, other = repo / ".claude" / "skills", repo.parent / "other"
    (skills / "folder").symlink_to(other)
    (skills / "file").symlink_to(repo / ".git" / "config")
    assert not approves(repo, "Write", str(skills / "folder" / "file"))
    assert not approves(repo, "Write", str(skills / "file"))
    # The folder of the skills is a link itself
    shutil.rmtree(skills)
    skills.symlink_to(other)
    assert not approves(repo, "Write", str(skills / "file"))


def test_the_handler_answers_the_agent_cli(repo: Path) -> None:
    config: Any = server_config(repo)
    server = config["mcpServers"]["factory"]
    assert server["command"] == sys.executable
    assert server["args"][0] == "-I"
    file = f"{repo}/.claude/skills/demo/SKILL.md"

    def call(number: int, tool: str) -> dict[str, object]:
        request = {"tool_name": tool, "input": {"file_path": file}}
        params = {"name": "approve", "arguments": request}
        return {"id": number, "method": "tools/call", "params": params}

    messages: list[dict[str, object]] = [
        {"id": 0, "method": "initialize", "params": {"protocolVersion": "v"}},
        {"method": "notifications/initialized"},
        {"id": 1, "method": "tools/list"},
        call(2, "Write"),
        call(3, "Bash"),
        {"id": 4, "method": "resources/list"},
    ]
    result = subprocess.run(
        [server["command"], *server["args"]],
        input="".join(f"{json.dumps(message)}\n" for message in messages),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    answers: list[Any] = [json.loads(line) for line in result.stdout.splitlines()]
    assert [answer["id"] for answer in answers] == [0, 1, 2, 3, 4]
    assert answers[0]["result"]["protocolVersion"] == "v"
    assert answers[1]["result"]["tools"][0]["name"] == "approve"
    allowed, denied = (
        json.loads(answer["result"]["content"][0]["text"]) for answer in answers[2:4]
    )
    assert allowed == {"behavior": "allow", "updatedInput": {"file_path": file}}
    assert denied["behavior"] == "deny"
    assert answers[4]["error"]["code"] == -32601


@pytest.mark.parametrize(
    ("criterion", "granted"),
    [
        ("Change `.claude/skills/demo/SKILL.md`", True),
        ("Change the files in .claude/skills/", True),
        ("Change the code", False),
        ("Change .claude/settings.json", False),
    ],
)
def test_only_a_criterion_lets_the_worker_write_the_skills(
    tmp_path: Path, criterion: str, granted: bool
) -> None:
    (tmp_path / "app" / ".git").mkdir(parents=True)
    agent = FakeAgent(writes=False, verdicts=[Verdicts(verdicts=[])])
    models = Models(analyst="analyst", worker="worker", reviewer="reviewer")
    settings = load_settings(ROOT / "config.example.toml").model_copy(
        update={"models": models, "rules_file": ""}
    )
    roles = Roles(settings, tmp_path, agent)
    # Outside the criteria, the path grants nothing
    named = "Change .claude/skills/"
    spec = make_spec(title=named, summary=named, criteria=["Other", criterion])
    state = State(
        ticket="T-1",
        request=named,
        requested_repo="app",
        repo=str(tmp_path / "app"),
        spec=spec,
    )
    roles.worker(state)
    # The next call follows the spec that is current then
    roles.worker(state.model_copy(update={"spec": make_spec()}))
    roles.pre_review(state, "diff")
    roles.reviewer_verdicts(state, "diff", "")
    roles.analyst_spec(state, None, "")
    assert agent.skills == [granted, False, False, False, False]


def test_the_analyst_is_told_when_to_name_the_skills() -> None:
    assert "a criterion names the\n  path inside `.claude/skills/`" in ANALYST
    assert "Otherwise no criterion names it." in ANALYST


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
