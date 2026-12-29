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

    @property
    def arguments(self) -> list[str]:
        """The shell and the variable that GitHub gives to a step."""
        return ["env", "CI=true", "bash", "-e", "-o", "pipefail", "-c", self.script]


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
    if "env" in workflow:
        return []
    return [s for job in table(workflow.get("jobs")).values() for s in steps(job)]


def steps(job: object) -> Iterator[Step]:
    data = table(job)
    default = table(table(data.get("defaults")).get("run"))
    if {"if", "env"} & data.keys():
        return
    for step in map(table, items(data.get("steps"))):
        settings = default | step
        needs = str([step, settings.get("working-directory")])
        # Another shell, a condition or its own variables ask for a real runner
        if "run" not in step or {"if", "env", "shell"} & settings.keys():
            continue
        if not any(word in needs for word in GITHUB_ONLY):
            folder = str(settings.get("working-directory", "."))
            yield Step(str(step["run"]).strip(), folder)
