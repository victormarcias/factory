"""The checks that need no agent: the spec, the workflows and the linter."""

import shlex
import subprocess
from collections.abc import Sequence
from pathlib import Path

from factory.git import RunBranch, secret_files
from factory.process import run
from factory.workflows import pull_request_steps

SHELL_CHARACTERS = set("|&;<>()$`\\\n*?~")
OUTPUT_LIMIT = 8000


def invalid_command(command: str) -> str | None:
    """Commands run without a shell, one program each."""
    if found := SHELL_CHARACTERS.intersection(command):
        return f"`{command}` uses shell characters: {' '.join(sorted(found))}"
    try:
        words = shlex.split(command)
    except ValueError as error:
        return f"`{command}` cannot be read: {error}"
    if not words:
        return "A command is empty."
    if words[0] in {"git", "gh"}:
        return f"`{command}` belongs to the factory, not to the checks."
    return None


def run_checks(
    branch: RunBranch,
    folder: Path,
    commands: Sequence[str],
    timeout: float,
    *,
    may_be_unchanged: bool = False,
) -> str:
    """Returns the first failure, or an empty text when everything passes."""
    branch.stage()
    if not branch.staged_files():
        # Without a change there is nothing for the commands to check
        return "" if may_be_unchanged else "Nothing changed in the repo."
    for command in commands:
        if failure := run_command(command, folder, timeout):
            return failure
    if failure := workflow_failure(branch, timeout):
        return failure
    # The commands may have written files of their own
    branch.stage()
    if failure := secret_failure(branch.staged_files()):
        return failure
    return hook_failure(branch)


def workflow_failure(branch: RunBranch, timeout: float) -> str:
    """Runs what GitHub will run on the pull request, up to the first failure."""
    for name, text in branch.base_workflows().items():
        for step in pull_request_steps(name, text):
            folder = branch.repo.path / step.folder
            if failure := run_program(
                f"`{step.script}`", step.arguments, folder, timeout
            ):
                return failure
    return ""


def secret_failure(names: list[str]) -> str:
    if secrets := secret_files(names):
        return f"These files may hold secrets and must go: {', '.join(secrets)}"
    return ""


def hook_failure(branch: RunBranch) -> str:
    hook = branch.run_commit_hook()
    if hook.code != 0:
        return describe("The commit hook", hook.output + hook.errors)
    return ""


def draft_blocker(branch: RunBranch) -> str:
    """Why the unfinished work cannot be committed. Empty when it can."""
    branch.stage()
    if not branch.changed_files():
        return "There is no change."
    if failure := secret_failure(branch.changed_files()) or hook_failure(branch):
        return failure
    # The hook may have written files of its own
    branch.stage()
    return secret_failure(branch.changed_files())


def run_command(command: str, folder: Path, timeout: float) -> str:
    return run_program(f"`{command}`", shlex.split(command), folder, timeout)


def run_program(
    name: str, arguments: Sequence[str], folder: Path, timeout: float
) -> str:
    try:
        result = run(arguments, folder, timeout=timeout)
    except OSError as error:
        return f"{name} cannot start: {error}"
    except subprocess.TimeoutExpired:
        return f"{name} ran out of time."
    if result.code == 0:
        return ""
    return describe(name, result.output + result.errors)


def describe(name: str, output: str) -> str:
    return f"{name} failed:\n{output.strip()[-OUTPUT_LIMIT:]}"
