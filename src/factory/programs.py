"""The programs that the script of the tester accepts.

It takes known test and dependency tools, and scripts of the repo. A program
that is not known is refused, and so is code written in the command itself. A
tool that can start other programs is taken only with the uses listed here, and
no argument may name a path outside the scope.
"""

import os
import re
import shlex
from collections.abc import Sequence
from pathlib import Path

# They only run tests, whatever their arguments are
RUNNERS = frozenset(
    {
        *("pytest", "py.test", "unittest", "tap", "ava", "mocha", "jest", "vitest"),
        *("cypress", "karma", "rspec", "phpunit", "bats", "ctest"),
        *("gradle", "mvn", "xcodebuild"),
    }
)
# They run targets that the repo defines. An option could define another one.
TARGETS = frozenset({"make", "rake", "just"})
# The first words that each of these tools may have
USES: dict[str, tuple[str, ...]] = {
    "npm": ("test", "run", "ci", "install"),
    "pnpm": ("test", "run", "install"),
    "yarn": ("test", "run", "install"),
    # `bun run` also starts the programs of the system
    "bun": ("test", "install"),
    "playwright": ("test", "install"),
    "pip": ("install",),
    "tox": ("run", "-e"),
    "nox": ("-s",),
    "hatch": ("test",),
    "pdm": ("install", "sync"),
    "swift": ("test", "build"),
    "dotnet": ("test", "restore", "build"),
    "flutter": ("test", "pub get"),
    "dart": ("test", "pub get"),
    "go": ("test", "mod download"),
    "cargo": ("test", "nextest run", "fetch"),
    "mix": ("test", "deps.get"),
    "composer": ("test", "install"),
}
# They work without a first word too
ALONE = frozenset({"tox", "nox", "yarn"})
# What makes a tool of the lists above start a program written in the command
STARTERS: dict[str, tuple[str, ...]] = {
    "go": ("-exec", "-toolexec"),
    "cargo": ("--config",),
    "npm": ("--script-shell",),
    "pnpm": ("--script-shell",),
    "mvn": ("exec:", ":exec"),
    "ctest": ("--test-command", "--build-"),
    "tox": ("-x", "--override"),
}
# A tool that starts another program, and the word that comes before its name
LAUNCHERS = {
    "uv": "run",
    "uvx": "",
    "npx": "",
    "bunx": "",
    "poetry": "run",
    "pipenv": "run",
    "bundle": "exec",
}
# What a launcher may do besides starting a program
DEPENDENCIES = ("sync", "install", "lock", "venv", "pip install", "pip sync")
# The options of a launcher that never take the next word as their value
FLAGS = frozenset(
    {
        *("--all-extras", "--all-groups", "--all-packages", "--dev", "--no-dev"),
        *("--locked", "--frozen", "--no-sync", "--isolated", "--exact"),
        *("--yes", "--no", "--no-install", "--quiet"),
    }
)
VALUES = ("--extra=", "--group=", "--with=", "--package=", "--from=")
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
    words = shlex.split(command)
    if outside := next((w for w in words if leaves(w, folder, scope)), None):
        return f"`{outside}` is outside {scope}."
    if allowed(words, folder, scope):
        return None
    return (
        f"`{command}` is not a known use of a test or dependency tool, nor a "
        "script of the repo. Write the options of a tool as `--name=value`."
    )


def leaves(word: str, folder: Path, scope: Path) -> bool:
    """Whether a word has a path outside the scope, also as the value of an option."""
    # The value of a short option may be next to its letter
    pieces = re.split(r"[=:,;@\s]", re.sub(r"^-[A-Za-z](?=[./])", "", word))
    paths = [p for p in pieces if p.startswith("/") or ".." in Path(p).parts]
    return any(
        not Path(os.path.normpath(folder / p)).is_relative_to(scope) for p in paths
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
    if name == "coverage":
        return allowed_coverage(rest, folder, scope)
    if any(s in word for word in rest for s in STARTERS.get(name, ())):
        return False
    if name in USES:
        return starts_with(rest, USES[name]) or (name in ALONE and not rest)
    if name in TARGETS:
        return not any(word.startswith("-") or "=" in word for word in rest)
    return name in RUNNERS or "/" in words[0]


def starts_with(words: Sequence[str], uses: Sequence[str]) -> bool:
    return any(list(words[: len(u.split())]) == u.split() for u in uses)


def allowed_launch(
    before: str, words: Sequence[str], folder: Path, scope: Path
) -> bool:
    rest = list(words)
    if before and (not rest or rest.pop(0) != before):
        # Without the word that starts a program, it manages dependencies
        return starts_with(words, DEPENDENCIES)
    while rest and rest[0].startswith("-"):
        option = rest.pop(0)
        if option not in FLAGS and not option.startswith(VALUES):
            return False
    if rest and rest[0].endswith(".py"):
        return is_script(rest[0], folder, scope)
    return allowed(rest, folder, scope)


def allowed_coverage(words: Sequence[str], folder: Path, scope: Path) -> bool:
    """`coverage run` starts a script or a module, as the interpreter does."""
    if not words or words[0] != "run":
        return starts_with(words, ("report", "xml", "html", "json", "combine", "erase"))
    rest = list(words[1:])
    while rest and (rest[0] in {"--branch", "--append", "-a", "-p"} or "=" in rest[0]):
        rest.pop(0)
    return allowed_script("python", rest, folder, scope)


def allowed_script(name: str, words: Sequence[str], folder: Path, scope: Path) -> bool:
    rest = list(words)
    while rest and rest[0] in INTERPRETERS[name]:
        rest.pop(0)
    if not rest:
        return False
    if name == "python" and rest[0] == "-m":
        # A module follows the same rules as the tool of its name
        return rest[1:2] == ["venv"] or allowed(rest[1:], folder, scope)
    if name == "node" and rest[0] == "--test":
        return all(is_script(word, folder, scope) for word in rest[1:])
    return is_script(rest[0], folder, scope)


def is_script(word: str, folder: Path, scope: Path) -> bool:
    """A file inside the scope. A link counts by its place, not by its target."""
    path = Path(os.path.normpath(folder / word))
    return path.is_relative_to(scope) and path.is_file()
