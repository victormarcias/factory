"""The checks that need no agent: the commands of the spec and the linter."""

import shlex
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

from factory.git import RunBranch, secret_files
from factory.models import UiCheck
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
    if failure := secret_failure(branch.staged_files()):
        return failure
    return hook_failure(branch)


def screenshot_name(folder: Path, image: str, repo: Path) -> str | None:
    """The image relative to the repo. None for a link or a path outside it."""
    target = folder / image
    resolved = target.resolve()
    if target.is_symlink() or not resolved.is_relative_to(repo.resolve()):
        return None
    return resolved.relative_to(repo.resolve()).as_posix()


def drop_screenshot(branch: RunBranch, folder: Path, ui: UiCheck) -> None:
    """A screenshot left in the repo never is part of the change."""
    if name := screenshot_name(folder, ui.image, branch.repo.path):
        branch.remove_if_new(name)


def take_screenshot(
    branch: RunBranch,
    folder: Path,
    ui: UiCheck,
    destination: Path,
    timeout: float,
) -> str:
    """Moves a new screenshot to `destination`, and leaves the repo as it was.

    Returns why there is none, or an empty text.
    """
    outside = f"{ui.image} is not a file of the repo."
    destination.unlink(missing_ok=True)
    drop_screenshot(branch, folder, ui)
    if screenshot_name(folder, ui.image, branch.repo.path) is None:
        return outside
    tree = branch.snapshot()
    image = folder / ui.image
    try:
        image.unlink(missing_ok=True)
        for command in ui.commands:
            if failure := run_command(command, folder, timeout):
                return failure
        if screenshot_name(folder, ui.image, branch.repo.path) is None:
            return outside
        if not image.is_file() or not image.stat().st_size:
            return f"The screenshot commands left no new image at {ui.image}."
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(image, destination)
        return ""
    finally:
        branch.restore(tree)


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
