"""The checks that need no agent: the commands of the spec and the linter."""

import shlex
import subprocess
from collections.abc import Sequence
from pathlib import Path

from factory.git import RunBranch, secret_files
from factory.process import run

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
    branch: RunBranch, folder: Path, commands: Sequence[str], timeout: float
) -> str:
    """Returns the first failure, or an empty text when everything passes."""
    branch.stage()
    if not branch.staged_files():
        return "Nothing changed in the repo."
    for command in commands:
        if failure := run_command(command, folder, timeout):
            return failure
    # The commands may have written files of their own
    branch.stage()
    if secrets := secret_files(branch.staged_files()):
        return f"These files may hold secrets and must go: {', '.join(secrets)}"
    hook = branch.run_commit_hook()
    if hook.code != 0:
        return describe("The commit hook", hook.output + hook.errors)
    return ""


def run_command(command: str, folder: Path, timeout: float) -> str:
    try:
        result = run(shlex.split(command), folder, timeout=timeout)
    except OSError as error:
        return f"`{command}` cannot start: {error}"
    except subprocess.TimeoutExpired:
        return f"`{command}` ran out of time."
    if result.code == 0:
        return ""
    return describe(f"`{command}`", result.output + result.errors)


def describe(name: str, output: str) -> str:
    return f"{name} failed:\n{output.strip()[-OUTPUT_LIMIT:]}"
