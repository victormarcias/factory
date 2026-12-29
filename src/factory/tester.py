"""The tester: finds the tests of the repo and runs them through the script."""

import shlex
import sys
from dataclasses import dataclass

from factory.agent import Script
from factory.errors import FactoryError
from factory.models import RepoCommand, State
from factory.record import Record
from factory.roles import Roles

TESTER_ATTEMPTS = 2


@dataclass(frozen=True)
class Tested:
    # The test commands of the repo, each with its folder relative to the repo
    commands: list[RepoCommand]
    cost_usd: float


def script(record: Record, timeout: float) -> Script:
    """`-I` keeps the files of the repo out of the imports of the script."""
    words = [sys.executable, "-I", "-m", "factory.record", str(record.path)]
    return Script(shlex.join(words), timeout)


def run_tester(roles: Roles, state: State, record: Record) -> Tested:
    """Stops the step when the tester leaves a test that it found without a run."""
    scope, repo = state.test_scope, state.repo_folder
    runner = script(record, record.read().timeout)
    reported: list[RepoCommand] = []
    missing: list[RepoCommand] = []
    cost = 0.0
    for _ in range(TESTER_ATTEMPTS):
        answer = roles.tester(state, runner, missing)
        cost += answer.cost_usd
        # What was missing stays required, even if the tester now leaves it out
        reported = [*missing, *answer.value.commands]
        found = [(c, record.find(scope / c.folder, c.command)) for c in reported]
        missing = [c for c, run in found if run is None]
        if not missing:
            commands = {
                (str((scope / c.folder).resolve().relative_to(repo)), run.command)
                for c, run in found
                if run
            }
            return Tested(
                [RepoCommand(folder=f, command=c) for f, c in sorted(commands)],
                cost,
            )
    names = ", ".join(f"`{c.command}` in {c.folder}" for c in missing)
    raise FactoryError(f"The tester found tests and did not run them: {names}")
