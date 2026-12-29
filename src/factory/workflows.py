"""The checks that GitHub runs on a pull request, taken from the workflows."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import cast

import yaml

from factory.errors import FactoryError

type Table = dict[object, object]

# Only GitHub can fill these in
GITHUB_ONLY = ("${{", "GITHUB_", "RUNNER_")


@dataclass(frozen=True)
class Step:
    script: str
    # Relative to the root of the repo
    folder: str
    # GitHub turns it on only for the steps that ask for bash by name
    pipefail: bool = False

    @property
    def arguments(self) -> list[str]:
        """The shell and the variable that GitHub gives to a step."""
        options = ["-e", "-o", "pipefail"] if self.pipefail else ["-e"]
        return ["env", "CI=true", "bash", *options, "-c", self.script]


def table(value: object) -> Table:
    return cast(Table, value) if isinstance(value, dict) else {}


def items(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def pull_request_steps(name: str, text: str) -> list[Step]:
    """The `run` steps of a workflow, without the ones that need GitHub."""
    try:
        workflow = table(yaml.safe_load(text))
    except yaml.YAMLError as error:
        raise FactoryError(f"Cannot read the workflow {name}: {error}") from error
    # YAML 1.1 reads the key `on` as true
    events = workflow.get(True, workflow.get("on"))
    if "pull_request" not in (events, *table(events), *items(events)):
        return []
    # Only GitHub knows if the pull request passes the filters of the event
    if "env" in workflow or table(events).get("pull_request"):
        return []
    default = run_defaults(workflow)
    jobs = table(workflow.get("jobs")).values()
    return [step for job in jobs for step in steps(job, default)]


def run_defaults(scope: Table) -> Table:
    return table(table(scope.get("defaults")).get("run"))


def may_fail(scope: Table) -> bool:
    return scope.get("continue-on-error", False) is not False


def steps(job: object, workflow_default: Table) -> Iterator[Step]:
    data = table(job)
    default = workflow_default | run_defaults(data)
    if {"if", "env"} & data.keys() or may_fail(data):
        return
    for step in map(table, items(data.get("steps"))):
        settings = default | step
        needs = str([step, settings.get("working-directory")])
        # Another shell, a condition or its own variables ask for a real runner
        if "run" not in step or {"if", "env"} & settings.keys():
            continue
        if settings.get("shell", "bash") != "bash" or may_fail(step):
            continue
        if not any(word in needs for word in GITHUB_ONLY):
            folder = str(settings.get("working-directory", "."))
            yield Step(str(step["run"]).strip(), folder, "shell" in settings)
