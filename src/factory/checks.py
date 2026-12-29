"""What a check needs around its commands: the change, secrets and linter."""

import shlex
import subprocess
from collections.abc import Callable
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
    branch: RunBranch,
    verify: Callable[[], str],
    *,
    may_be_unchanged: bool = False,
) -> str:
    """Returns why the change fails, or an empty text when everything passes.

    `verify` runs the commands and the tests, and returns their failures.
    """
    branch.stage()
    if not branch.staged_files():
        # Without a change there is nothing for the commands to check
        return "" if may_be_unchanged else "Nothing changed in the repo."
    if failure := verify():
        return failure
    # The commands may have written files of their own
    branch.stage()
    if failure := secret_failure(branch.staged_files()):
        return failure
    return hook_failure(branch)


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


def execute(command: str, folder: Path, timeout: float) -> tuple[int, str]:
    """The exit code and the output. The codes of the failures are the shell's."""
    try:
        result = run(shlex.split(command), folder, timeout=timeout)
    except OSError as error:
        return 127, f"It cannot start: {error}"
    except subprocess.TimeoutExpired:
        return 124, "It ran out of time."
    return result.code, result.output + result.errors


def run_command(command: str, folder: Path, timeout: float) -> str:
    code, output = execute(command, folder, timeout)
    return describe(f"`{command}`", output) if code else ""


def describe(name: str, output: str) -> str:
    return f"{name} failed:\n{output.strip()[-OUTPUT_LIMIT:]}"
