from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import FakeAgent, git, make_spec

from factory.errors import FactoryError
from factory.process import run
from factory.runs import Runs
from factory.workflows import Step, pull_request_steps

type MakeRuns = Callable[..., Runs]

WORKFLOW = """\
on:
  pull_request:
jobs:
  tests:
    steps:
      - uses: actions/checkout@v6
      - run: "! grep bad note.txt"
"""


def add_workflow(root: Path, text: str) -> None:
    app = root / "app"
    (app / ".github" / "workflows").mkdir(parents=True)
    (app / ".github" / "workflows" / "tests.yml").write_text(text)
    git(app, "add", "-A")
    git(app, "commit", "-qm", "Tests")
    git(app, "push", "-q")


def approve(runs: Runs) -> dict[str, object]:
    runs.start("dev-1", "Add a note", "app")
    return runs.resume("dev-1", "approve")


def test_a_failed_step_goes_back_to_the_worker(root: Path, make_runs: MakeRuns) -> None:
    add_workflow(root, WORKFLOW)
    # The command of the spec always passes, so only the workflow can fail
    spec = make_spec(commands=["true"])
    agent = FakeAgent(specs=[spec], texts=["bad", "ok"])
    result = approve(make_runs(agent))
    assert (result["status"], result["iterations"]) == ("delivered", 2)
    assert "`! grep bad note.txt` failed:\nbad" in agent.calls[2][1]
    assert agent.count("reviewer") == 1


def test_a_failed_step_opens_no_ready_pull_request(
    root: Path, make_runs: MakeRuns
) -> None:
    add_workflow(root, WORKFLOW)
    agent = FakeAgent(specs=[make_spec(commands=["true"])], texts=["bad"])
    result = approve(make_runs(agent, max_iterations=1))
    assert result["status"] == "unresolved"
    assert agent.count("reviewer") == 0


def test_the_worker_cannot_edit_its_checks(root: Path, make_runs: MakeRuns) -> None:
    add_workflow(root, WORKFLOW)
    agent = FakeAgent(
        specs=[make_spec(commands=["true"])],
        texts=["bad"],
        files={".github/workflows/tests.yml": "on: push\n"},
    )
    assert approve(make_runs(agent, max_iterations=1))["status"] == "unresolved"


@pytest.mark.parametrize(
    "events", ["pull_request", "[push, pull_request]", "{push: , pull_request: }"]
)
def test_every_way_to_name_the_event_counts(events: str) -> None:
    text = f"on: {events}\njobs: {{a: {{steps: [{{run: npm test}}]}}}}"
    assert pull_request_steps("a.yml", text) == [Step("npm test", ".")]


def test_a_workflow_of_another_event_does_not_run() -> None:
    text = "on: push\njobs: {a: {steps: [{run: ./deploy.sh}]}}"
    assert pull_request_steps("a.yml", text) == []


def test_the_steps_keep_their_order_and_folder() -> None:
    text = """\
on: pull_request
jobs:
  a:
    steps:
      - run: npm ci
      - run: npm test
        working-directory: web
  b:
    defaults: {run: {working-directory: android}}
    steps:
      - run: ./gradlew test
"""
    assert pull_request_steps("a.yml", text) == [
        Step("npm ci", "."),
        Step("npm test", "web"),
        Step("./gradlew test", "android"),
    ]


def test_the_closest_default_wins() -> None:
    text = """\
on: pull_request
defaults: {run: {working-directory: web, shell: python}}
jobs:
  a:
    steps:
      - run: print(1)
      - run: npm test
        shell: bash
  b:
    defaults: {run: {working-directory: android, shell: bash}}
    steps:
      - run: ./gradlew test
      - run: ./x.sh
        working-directory: tools
"""
    assert pull_request_steps("a.yml", text) == [
        Step("npm test", "web", pipefail=True),
        Step("./gradlew test", "android", pipefail=True),
        Step("./x.sh", "tools", pipefail=True),
    ]


@pytest.mark.parametrize(("shell", "code"), [("", 0), (", shell: bash", 1)])
def test_a_broken_pipe_fails_only_with_bash_by_name(shell: str, code: int) -> None:
    text = f'on: pull_request\njobs: {{a: {{steps: [{{run: "false | true"{shell}}}]}}}}'
    [step] = pull_request_steps("a.yml", text)
    assert run(step.arguments, Path.cwd()).code == code


@pytest.mark.parametrize(
    "step",
    [
        "{uses: actions/checkout@v6}",
        "{run: ./x.sh, if: always()}",
        "{run: ./x.sh, env: {A: b}}",
        "{run: print(1), shell: python}",
        "{run: ./x.sh, continue-on-error: true}",
        '{run: "echo ${{ secrets.KEY }}"}',
        '{run: "echo a=b >> $GITHUB_ENV"}',
    ],
)
def test_a_step_that_needs_github_is_left_out(step: str) -> None:
    text = f"on: pull_request\njobs: {{a: {{steps: [{step}, {{run: npm test}}]}}}}"
    assert pull_request_steps("a.yml", text) == [Step("npm test", ".")]


@pytest.mark.parametrize(
    "text",
    [
        "on: pull_request\nenv: {A: b}\njobs: {a: {steps: [{run: ./x.sh}]}}",
        "on: pull_request\njobs: {a: {env: {A: b}, steps: [{run: ./x.sh}]}}",
        "on: pull_request\njobs: {a: {if: always(), steps: [{run: ./x.sh}]}}",
        "on: pull_request\njobs: {a: {continue-on-error: true, steps: [{run: x}]}}",
        "on: {pull_request: {paths: [web/**]}}\njobs: {a: {steps: [{run: ./x.sh}]}}",
        "on: {pull_request: {types: [closed]}}\njobs: {a: {steps: [{run: ./x.sh}]}}",
    ],
)
def test_what_needs_github_leaves_out_its_whole_scope(text: str) -> None:
    assert pull_request_steps("a.yml", text) == []


def test_a_step_that_must_pass_runs() -> None:
    step = "{run: npm test, continue-on-error: false}"
    text = f"on: pull_request\njobs: {{a: {{steps: [{step}]}}}}"
    assert pull_request_steps("a.yml", text) == [Step("npm test", ".")]


def test_a_broken_workflow_stops_the_step() -> None:
    with pytest.raises(FactoryError, match=r"Cannot read the workflow a\.yml"):
        pull_request_steps("a.yml", "on: [")
