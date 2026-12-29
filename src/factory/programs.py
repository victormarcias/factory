"""The programs that the script of the tester accepts.

It takes known test and dependency tools, and scripts of the repo. A program
that is not known is refused, and so is code written in the command itself.
"""

import os
import re
import shlex
from collections.abc import Sequence
from pathlib import Path

TOOLS = frozenset(
    {
        # Python
        *("pytest", "py.test", "unittest", "coverage", "tox", "nox", "hatch"),
        *("pip", "pdm", "venv"),
        # JavaScript
        *("vitest", "jest", "mocha", "ava", "tap", "playwright", "cypress", "karma"),
        # JVM, Apple, .NET and mobile
        *("gradle", "mvn", "swift", "xcodebuild", "dotnet", "flutter", "dart"),
        # Other languages
        *("go", "cargo", "rake", "rspec", "phpunit", "composer", "mix"),
        *("make", "cmake", "ctest", "bats", "just"),
    }
)
# Package managers, and their words that start any other program
MANAGERS = frozenset({"npm", "pnpm", "yarn", "bun"})
STARTERS = frozenset({"exec", "x", "dlx"})
# A tool that starts another program, and the words that come before its name
LAUNCHERS = {
    "uv": ("run",),
    "uvx": (),
    "npx": (),
    "bunx": (),
    "poetry": ("run",),
    "pipenv": ("run",),
    "bundle": ("exec",),
}
# What a launcher may do besides starting a program
DEPENDENCY_WORDS = frozenset({"sync", "install", "lock", "pip", "venv"})
SHELL_OPTIONS = frozenset({"-e", "-u", "-x", "-eu", "-ex", "-eux"})
# The options that each interpreter may have before its script
INTERPRETERS: dict[str, frozenset[str]] = {
    "sh": SHELL_OPTIONS,
    "bash": SHELL_OPTIONS,
    "zsh": SHELL_OPTIONS,
    "python": frozenset({"-B", "-I", "-u"}),
    "node": frozenset(),
    "ruby": frozenset(),
}


def refused_program(command: str, folder: Path, scope: Path) -> str | None:
    """Why the script does not run a command, or None when it does."""
    if allowed(shlex.split(command), folder, scope):
        return None
    return (
        f"`{command}` is not a known test or dependency tool, nor a script of "
        "the repo. Write the options of a tool as `--name=value`."
    )


def allowed(words: Sequence[str], folder: Path, scope: Path) -> bool:
    if not words:
        return False
    # The interpreter of a virtual environment has its folder before its name
    name, rest = os.path.basename(words[0]), words[1:]
    if words[0] != name and not is_script(words[0], folder, scope):
        return False
    # python3.13 is python
    name = re.sub(r"[\d.]+$", "", name)
    if name in INTERPRETERS:
        return allowed_script(name, rest, folder, scope)
    if name in LAUNCHERS:
        return allowed_launch(LAUNCHERS[name], rest, folder, scope)
    if name in MANAGERS:
        return bool(rest) and not rest[0].startswith("-") and rest[0] not in STARTERS
    return name in TOOLS or "/" in words[0]


def allowed_launch(
    before: Sequence[str], words: Sequence[str], folder: Path, scope: Path
) -> bool:
    if before and tuple(words[: len(before)]) != tuple(before):
        return bool(words) and words[0] in DEPENDENCY_WORDS
    rest = list(words[len(before) :])
    while rest and rest[0].startswith("--"):
        rest.pop(0)
    if rest and rest[0].endswith(".py"):
        return is_script(rest[0], folder, scope)
    return allowed(rest, folder, scope)


def allowed_script(name: str, words: Sequence[str], folder: Path, scope: Path) -> bool:
    rest = list(words)
    while rest and rest[0] in INTERPRETERS[name]:
        rest.pop(0)
    if not rest:
        return False
    if name == "python" and rest[0] == "-m":
        return len(rest) > 1 and rest[1] in TOOLS
    if name == "node" and rest[0] == "--test":
        # Its other arguments are test files, never code
        return not any(word.startswith("-") for word in rest[1:])
    return is_script(rest[0], folder, scope)


def is_script(word: str, folder: Path, scope: Path) -> bool:
    """A file inside the scope. A link counts by its place, not by its target."""
    path = Path(os.path.normpath(folder / word))
    return path.is_relative_to(scope) and path.is_file()
