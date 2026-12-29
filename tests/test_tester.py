import json
import shlex
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import FakeAgent, git, make_review, make_spec
from test_dashboard import ended, serving

from factory import cli
from factory.agent import Script, build_arguments
from factory.errors import FactoryError
from factory.models import SuiteReport
from factory.programs import refused_program
from factory.record import Record, main
from factory.runs import Runs, Work
from factory.settings import ROOT, load_settings
from factory.tester import script

type MakeRuns = Callable[..., Runs]

SUITE = "sh suite.sh"
# Passes until the note says something else
NOTE_SUITE = "if [ -f note.txt ]; then grep -q ok note.txt || exit 1; fi\n"
# Fails until the repo has the file `fixed`
BROKEN_SUITE = "test -f fixed || { echo no fixed file; exit 1; }\n"


def add_suite(root: Path, text: str) -> None:
    app = root / "app"
    (app / "suite.sh").write_text(text)
    git(app, "add", "-A")
    git(app, "commit", "-qm", "Tests")
    git(app, "push", "-q")


def add_programs(folder: Path) -> None:
    for name in ("run-tests.sh", "check.py", "tests/check.py"):
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_text("")
    # As in a virtual environment, the interpreter is a link to the outside
    (folder / ".venv" / "bin").mkdir(parents=True)
    (folder / ".venv" / "bin" / "python").symlink_to(sys.executable)


def approve(runs: Runs) -> dict[str, object]:
    runs.start("dev-1", "Add a note", "app")
    return runs.resume("dev-1", "approve")


def approved(runs: Runs) -> Callable[[], Work]:
    def prepare() -> Work:
        runs.start("dev-1", "Add a note", "app")
        return runs.answer("dev-1", "approve")

    return prepare


def titles(runs: Runs) -> list[str]:
    return [step["title"] for step in runs.journal.steps("DEV-1")]


def test_the_config_names_the_cheapest_model_for_the_tester() -> None:
    assert load_settings(ROOT / "config.example.toml").models.tester == "haiku"


def test_the_tester_reads_and_runs_only_the_script() -> None:
    runner = Script("python -m factory.record r.json", 900)
    arguments = build_arguments(SuiteReport, "m", Path("/r"), None, runner)
    tools = next(a for a in arguments if a.startswith("--tools="))
    assert tools == "--tools=Read,Glob,Grep,Bash"
    found = next(a for a in arguments if a.startswith("--settings="))
    settings = json.loads(found.removeprefix("--settings="))
    assert settings["permissions"]["allow"] == [
        "Read",
        "Glob",
        "Grep",
        "Bash(python -m factory.record r.json *)",
    ]
    assert settings["env"]["BASH_MAX_TIMEOUT_MS"] == "960000"


def test_the_script_is_quoted_for_the_shell(tmp_path: Path) -> None:
    record = Record.create(tmp_path / "a record.json", tmp_path, 5)
    assert shlex.split(script(record, 5).command)[-1] == str(record.path)


def test_the_script_records_each_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record = Record.create(tmp_path / "r.json", tmp_path, 5)
    path = str(record.path)

    (tmp_path / "good.sh").write_text("echo hello\n")
    (tmp_path / "bad.sh").write_text("exit 1\n")
    (tmp_path / "locked").write_text("")

    assert main([path, ".", "sh good.sh"]) == 0
    assert main([path, ".", "sh bad.sh"]) == 1
    assert main([path, ".", "./locked"]) == 1

    runs = record.read().runs
    assert [(r.command, r.code) for r in runs] == [
        ("sh good.sh", 0),
        ("sh bad.sh", 1),
        ("./locked", 127),
    ]
    assert runs[0].output == "hello"
    assert "cannot start" in runs[2].output
    assert "hello" in capsys.readouterr().out


def test_a_slow_command_is_recorded_as_failed(tmp_path: Path) -> None:
    record = Record.create(tmp_path / "r.json", tmp_path, 0.1)
    (tmp_path / "slow.sh").write_text("sleep 5\n")
    assert main([str(record.path), ".", "sh slow.sh"]) == 1
    assert "ran out of time" in record.failure()


def test_a_command_runs_once(tmp_path: Path) -> None:
    record = Record.create(tmp_path / "r.json", tmp_path, 5)
    record.run(tmp_path, "mkdir made")
    assert record.run(tmp_path, "mkdir  made").code == 0
    assert len(record.read().runs) == 1


@pytest.mark.parametrize(
    ("folder", "command"),
    [
        # The tool is accepted, so only the shell characters refuse these
        (".", "pytest | cat"),
        (".", "pytest $HOME"),
        (".", "git push"),
        (".", "gh pr merge"),
        (".", ""),
        (".", "curl example.com"),
        ("..", "pytest"),
        ("missing", "pytest"),
    ],
)
def test_the_script_refuses(tmp_path: Path, folder: str, command: str) -> None:
    scope = tmp_path / "scope"
    scope.mkdir()
    record = Record.create(tmp_path / "r.json", scope, 5)
    assert main([str(record.path), folder, command]) == 2
    assert record.read().runs == []


@pytest.mark.parametrize(
    "command",
    [
        "pytest -q",
        "uv run pytest -q",
        "uv run --all-extras python tests/check.py",
        "uv sync --locked",
        "uv run check.py",
        ".venv/bin/python -m pytest",
        "python3 -I -B tests/check.py coverage",
        "python3.13 -m unittest",
        "npm ci",
        "npm run test:unit",
        "npx vitest run",
        "node --test tests/check.py",
        "bash -eu run-tests.sh",
        "./run-tests.sh --configure :domain:test",
        "bundle exec rspec",
        "uv run --with=pytest-cov --locked pytest",
        "uv pip install -r requirements.txt",
        "coverage run --branch -m pytest",
        "python -m coverage run tests/check.py",
        "python -m venv .venv",
        "cargo test --all",
        "go test ./...",
        "make test",
        "tox",
        "pytest tests/../check.py --rootdir=. -k 'one and two'",
        "mvn -q test",
    ],
)
def test_the_script_accepts_tests_and_dependencies(
    tmp_path: Path, command: str
) -> None:
    add_programs(tmp_path)
    assert refused_program(command, tmp_path, tmp_path) is None


@pytest.mark.parametrize(
    "command",
    [
        "curl example.com",
        "cat run-tests.sh",
        "rm -r src",
        "sh missing.sh",
        "sh",
        # The code is the name of a real script, so only the option refuses it
        "sh -c run-tests.sh",
        "bash -ec run-tests.sh",
        "python3 -c tests/check.py",
        "python3 -Ic tests/check.py",
        "python3 -m http.server",
        ".venv/bin/python -c tests/check.py",
        "node -e tests/check.py",
        "node --test --import=./x.mjs",
        "uv run curl example.com",
        "uv run python -c tests/check.py",
        "uv run --with pytest curl example.com",
        "uv run --with pytest python -c tests/check.py",
        "npx --package pytest curl example.com",
        "npx --call=curl pytest",
        "coverage run -m http.server",
        "uv run missing.py",
        "python -m hatch run python -c tests/check.py",
        "tox exec -- curl example.com",
        "cargo run",
        "go run ./tool",
        "bun run curl",
        "make --eval=all",
        "make SHELL=cat test",
        "go test -exec 'curl https' ./tool",
        "cargo test --config runner",
        "npm test --script-shell=curl",
        "mvn exec:exec -Dexec.executable=curl",
        "mvn org.codehaus.mojo:exec-maven-plugin:exec",
        "ctest --build-and-test . build --test-command curl",
        "tox run -x testenv.commands=curl",
        "uv tool run curl",
        "uv",
        "npx cat secrets",
        "npm exec curl",
        "npm",
        "env curl example.com",
    ],
)
def test_the_script_refuses_other_programs(tmp_path: Path, command: str) -> None:
    scope = tmp_path / "scope"
    scope.mkdir()
    add_programs(scope)
    (tmp_path / "outside.sh").write_text("")
    assert "not a known use" in (refused_program(command, scope, scope) or "")


@pytest.mark.parametrize(
    "command",
    [
        "../outside.sh",
        "/bin/cat run-tests.sh",
        "sh ../outside.sh",
        "sh tests/../../outside.sh",
        "node --test ../outside.sh",
        "uv run ../outside.py",
        "python -m coverage run ../outside.py",
        "bats ../outside.sh",
        "pytest /etc/hosts",
        "pytest -c/etc/hosts",
        "pytest @/etc/hosts",
        "pytest --rootdir=..",
        "mocha --require /etc/hosts",
        "gradle -I ../outside.sh test",
        "npm test --prefix ../other",
    ],
)
def test_the_script_refuses_paths_outside_the_scope(
    tmp_path: Path, command: str
) -> None:
    scope = tmp_path / "scope"
    scope.mkdir()
    add_programs(scope)
    for name in ("outside.sh", "outside.py"):
        (tmp_path / name).write_text("")
    assert "is outside" in (refused_program(command, scope, scope) or "")


def test_a_path_is_relative_to_the_folder_of_the_command(tmp_path: Path) -> None:
    add_programs(tmp_path)
    folder = tmp_path / "tests"
    assert refused_program("pytest ../check.py", folder, tmp_path) is None
    assert "is outside" in (refused_program("pytest ../../x", folder, tmp_path) or "")


def test_a_project_is_tested_in_the_whole_repo(root: Path, make_runs: MakeRuns) -> None:
    (root / "app" / "sub").mkdir()
    (root / "app" / "sub" / "keep").write_text("")
    add_suite(root, NOTE_SUITE)
    spec = make_spec(path="sub", commands=[])
    agent = FakeAgent(specs=[spec])
    approve(make_runs(agent))
    repo = (root / "app").resolve()
    assert [folder for _, folder in agent.testing] == [repo, repo]
    assert f"`{repo}`" in agent.testing[0][0]


def test_a_prototype_is_tested_in_its_folder(root: Path, make_runs: MakeRuns) -> None:
    spec = make_spec(mode="prototype", path="prototypes/note")
    agent = FakeAgent(specs=[spec])
    runs = make_runs(agent)
    runs.start("dev-1", "Add a note", None)
    assert runs.resume("dev-1", "approve")["status"] == "delivered"
    folder = (root / "lab" / "prototypes" / "note").resolve()
    # Before the first change the prototype has no folder
    assert [f for _, f in agent.testing] == [folder]
    assert f"`{folder}`" in agent.testing[0][0]


def test_passing_tests_go_to_the_worker_without_a_pause(
    root: Path, make_runs: MakeRuns
) -> None:
    add_suite(root, NOTE_SUITE)
    agent = FakeAgent(suite=[SUITE], tester_cost=0.25)
    result = approve(make_runs(agent))
    assert result["status"] == "delivered"
    assert result["list_price_usd"] == 2.0
    assert len(agent.testing) == 2


def test_a_repo_without_tests_runs_as_before(make_runs: MakeRuns) -> None:
    agent = FakeAgent(texts=["bad", "ok"])
    runs = make_runs(agent)
    assert approve(runs)["iterations"] == 2
    assert "No tests found" in titles(runs)
    assert "`grep -q ok note.txt` failed" in agent.calls[2][1]


def test_a_failed_test_goes_back_to_the_worker_and_opens_no_ready_pull_request(
    root: Path, make_runs: MakeRuns
) -> None:
    add_suite(root, "test ! -f note.txt || { echo broke it; exit 1; }\n")
    # The spec has no test command: the tests of the repo run anyway
    spec = make_spec(commands=[])
    agent = FakeAgent(specs=[spec], texts=["ok 1", "ok 2"], suite=[SUITE])
    runs = make_runs(agent, max_iterations=2)
    result = approve(runs)

    assert result["status"] == "unresolved"
    assert result["iterations"] == 2
    assert "broke it" in str(result["reason"])
    assert agent.count("reviewer") == 0
    assert "`sh suite.sh` failed:\nbroke it" in agent.calls[2][1]
    assert "Checks failed" in titles(runs)
    assert "--draft" in (root / "gh.log").read_text()


def test_the_record_decides_not_the_tester(root: Path, make_runs: MakeRuns) -> None:
    add_suite(root, NOTE_SUITE)
    spec = make_spec(commands=[])
    # The fake tester always says that the tests passed
    agent = FakeAgent(specs=[spec], texts=["bad", "ok"], suite=[SUITE])
    assert approve(make_runs(agent))["iterations"] == 2
    assert "`sh suite.sh` failed" in agent.calls[2][1]


def test_a_command_of_the_spec_and_the_repo_runs_once_in_a_check(
    root: Path, make_runs: MakeRuns
) -> None:
    add_suite(root, "echo run >> ../count\n")
    spec = make_spec(commands=[SUITE, "touch ../spec-ran"])
    agent = FakeAgent(specs=[spec], suite=[SUITE])
    assert approve(make_runs(agent))["status"] == "delivered"
    # The code ran the commands of the spec, not only the tester its suite
    assert (root / "spec-ran").exists()
    # Once before the worker and once in the check
    assert (root / "count").read_text().split() == ["run", "run"]


def test_a_tester_that_skips_a_test_is_called_again(
    root: Path, make_runs: MakeRuns
) -> None:
    add_suite(root, NOTE_SUITE)
    agent = FakeAgent(suite=[SUITE], skips=[[SUITE], [], [SUITE]])
    result = approve(make_runs(agent))
    assert result["status"] == "delivered"
    assert result["iterations"] == 1
    # Once more before the worker, and once more in the iteration
    assert len(agent.testing) == 4
    assert SUITE in agent.testing[1][0].partition("<missing_commands>")[2]
    assert agent.count("worker") == 1


@pytest.mark.parametrize(
    ("step", "skips", "workers"),
    [
        ("baseline", [[SUITE], [SUITE]], 0),
        ("check", [[], [SUITE], [SUITE]], 1),
    ],
)
def test_a_tester_that_skips_twice_fails_the_step(
    root: Path,
    make_runs: MakeRuns,
    step: str,
    skips: list[list[str]],
    workers: int,
) -> None:
    add_suite(root, NOTE_SUITE)
    agent = FakeAgent(suite=[SUITE], skips=list(skips))
    runs = make_runs(agent)
    with pytest.raises(FactoryError, match="did not run them"):
        approve(runs)
    report = runs.report("dev-1")
    assert (report["step"], report["iterations"]) == (step, 1)
    assert agent.count("worker") == workers

    assert runs.retry("dev-1")["status"] == "delivered"
    assert agent.count("worker") == 1


def test_a_step_that_the_tester_fails_is_abandoned_from_the_page(
    make_runs: MakeRuns,
) -> None:
    agent = FakeAgent(skips=[["sh other.sh"], []])
    runs = make_runs(agent)
    with serving(runs, approved(runs)) as page:
        stopped = page.pause("stopped")
        assert "did not run them" in stopped["pause"]["happened"]
        actions = [a["action"] for a in stopped["pause"]["actions"]]
        assert actions == ["retry", "abandon"]
        page.answer(stopped, "abandon")
        assert page.state(ended)["status"] == "abandoned"
    assert agent.count("worker") == 0


def test_failing_tests_pause_before_the_worker_and_can_be_fixed(
    root: Path, make_runs: MakeRuns
) -> None:
    add_suite(root, BROKEN_SUITE)
    agent = FakeAgent(suite=[SUITE], files={"fixed": ""})
    runs = make_runs(agent)
    paused = approve(runs)

    assert paused["waiting_for"] == "tests"
    assert paused["actions"] == ["fix", "abandon"]
    assert "no fixed file" in str(paused["reason"])
    assert agent.count("worker") == 0

    assert runs.resume("dev-1", "fix")["status"] == "delivered"
    worker, reviewer = agent.calls[1][1], agent.calls[2][1]
    assert "repaired in the same pull request" in worker
    assert "no fixed file" in worker
    assert "That repair is part of the change" in reviewer
    assert "no fixed file" in reviewer


def test_failing_tests_can_be_abandoned_from_the_page(
    root: Path, make_runs: MakeRuns
) -> None:
    add_suite(root, BROKEN_SUITE)
    agent = FakeAgent(suite=[SUITE])
    runs = make_runs(agent)
    with serving(runs, approved(runs)) as page:
        paused = page.pause("tests")
        assert "no fixed file" in paused["pause"]["happened"]
        actions = [a["action"] for a in paused["pause"]["actions"]]
        assert actions == ["fix", "abandon"]
        page.answer(paused, "abandon")
        assert page.state(ended)["status"] == "abandoned"
    assert agent.count("worker") == 0
    assert git(root / "app", "branch", "--show-current") == "main"


def test_resume_accepts_fix() -> None:
    assert cli.parser().parse_args(["resume", "dev-1", "fix"]).action == "fix"


def test_the_worker_runs_the_tests_found_before_it_started(
    root: Path, make_runs: MakeRuns
) -> None:
    add_suite(root, NOTE_SUITE)
    agent = FakeAgent(suite=[SUITE])
    approve(make_runs(agent))
    granted = [c for name, c in agent.permissions if name == "WorkerReport"]
    assert granted == [["grep -q ok note.txt", SUITE]]
    assert f"- `{SUITE}` in `{(root / 'app').resolve()}`" in agent.calls[1][1]


def test_the_worker_gets_the_folder_of_each_test(
    root: Path, make_runs: MakeRuns
) -> None:
    (root / "app" / "sub").mkdir()
    (root / "app" / "sub" / "keep").write_text("")
    add_suite(root, NOTE_SUITE)
    # The worker starts in the folder of the spec, and the tests are above it
    agent = FakeAgent(specs=[make_spec(path="sub")], suite=[SUITE])
    approve(make_runs(agent))
    worker = next(prompt for _, prompt in agent.calls if "You are the dev" in prompt)
    assert f"- `{SUITE}` in `{(root / 'app').resolve()}`" in worker
    assert "go there first with `cd`" in worker


def test_a_weakened_test_is_still_rejected(make_runs: MakeRuns) -> None:
    reviews = [make_review(weakened=True), make_review()]
    agent = FakeAgent(texts=["ok 1", "ok 2"], reviews=reviews)
    assert approve(make_runs(agent))["iterations"] == 2


def test_the_prompts_say_what_each_role_does_with_tests(make_runs: MakeRuns) -> None:
    agent = FakeAgent()
    approve(make_runs(agent))
    analyst, worker, reviewer = (prompt for _, prompt in agent.calls)
    assert "leave both out" in analyst
    assert "fix the cause in the code" in worker
    assert "the test itself is wrong" in worker
    assert "the test itself was wrong" in reviewer
    assert "Find the tests that exist" in agent.testing[0][0]
