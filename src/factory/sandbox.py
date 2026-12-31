"""The OS sandbox of the worker: what it writes, reads and connects to."""

import os
import platform
import stat
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from factory.errors import FactoryError
from factory.process import run

SECRET_FILES = ("//**/.env", "//**/.env.*", "//**/.cv-secret")
# Keys and GitHub credentials, as files or folders
SECRET_PATHS = (
    "~/.ssh",
    "~/.aws",
    "~/.gnupg",
    "~/.config/gh",
    "~/.config/git/credentials",
    "~/.git-credentials",
    "~/.netrc",
    "~/.npmrc",
    "~/Library/Keychains",
)
# What an agent gets from the environment of the user
AGENT_VARIABLES = frozenset(
    {
        # The basics of the system
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TERM",
        "TZ",
        "TMPDIR",
        "TMP",
        "TEMP",
        # The language
        "LANG",
        "LANGUAGE",
        "LC_ALL",
        "LC_COLLATE",
        "LC_CTYPE",
        "LC_MESSAGES",
        "LC_MONETARY",
        "LC_NUMERIC",
        "LC_TIME",
        # The agent CLI: its folder, its session and its certificates
        "CLAUDE_CONFIG_DIR",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "NODE_EXTRA_CA_CERTS",
    }
)
# Programs that have to work for the sandbox of each system
PROBES = {
    "Darwin": (("sandbox-exec", "-p", "(version 1)(allow default)", "true"),),
    "Linux": (("bwrap", "--ro-bind", "/", "/", "true"), ("socat", "-V")),
}


@dataclass(frozen=True)
class Sandbox:
    """Where a worker may write and what it may connect to."""

    clone: Path
    # Temporary folder of the run, for the package caches
    scratch: Path
    domains: tuple[str, ...]

    def environment(self) -> dict[str, str]:
        return {
            "UV_CACHE_DIR": str(self.scratch / "uv"),
            "npm_config_cache": str(self.scratch / "npm"),
            "npm_config_userconfig": str(self.scratch / "npmrc"),
            "PIP_CACHE_DIR": str(self.scratch / "pip"),
            # The sandbox of macOS has no access to the trust service of the
            # system, so pip verifies with its own certificates
            "PIP_USE_DEPRECATED": "legacy-certs",
        }

    def edit_rules(self) -> tuple[list[str], list[str]]:
        """What the file tools may edit, and what they never do."""
        # A rule with two slashes is an absolute path
        allowed = [f"Edit(/{folder}/**)" for folder in (self.clone, self.scratch)]
        git = self.clone / ".git"
        return allowed, [f"Edit(/{git})", f"Edit(/{git}/**)"]

    def settings(self, environment: Mapping[str, str]) -> dict[str, object]:
        return {
            "enabled": True,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": False,
            "failIfUnavailable": True,
            "filesystem": {
                "allowWrite": [str(self.clone), str(self.scratch)],
                "denyWrite": [str(self.clone / ".git")],
                "denyRead": secret_paths(environment),
            },
            "network": {"allowedDomains": list(self.domains)},
        }


def scratch_folder(ticket: str) -> Path:
    base = Path(tempfile.gettempdir()).resolve() / f"factory-{os.getuid()}"
    return base / ticket


def make_scratch(folder: Path) -> None:
    """Creates it where no other user of the system can write."""
    base = folder.parent
    base.mkdir(mode=0o700, exist_ok=True)
    # Not followed: a link may lead to a folder of someone else
    found = base.lstat()
    private = stat.S_ISDIR(found.st_mode) and not found.st_mode & 0o077
    if not private or found.st_uid != os.getuid():
        raise FactoryError(f"{base} is not a private folder of this user: remove it.")
    folder.mkdir(exist_ok=True)


def secret_paths(environment: Mapping[str, str]) -> list[str]:
    """The known places, and the ones that a variable moves."""
    paths: list[str] = [*SECRET_PATHS]
    if folder := environment.get("XDG_CONFIG_HOME"):
        paths += [f"{folder}/gh", f"{folder}/git/credentials"]
    if folder := environment.get("GH_CONFIG_DIR"):
        paths.append(folder)
    return paths


def read_rules(environment: Mapping[str, str] = os.environ) -> list[str]:
    """What no agent reads."""
    paths = [*SECRET_FILES]
    for path in secret_paths(environment):
        # An absolute path needs a second slash in a rule
        rule = f"/{path}" if path.startswith("/") else path
        paths += [rule, f"{rule}/**"]
    return [f"Read({path})" for path in paths]


def agent_environment(environment: Mapping[str, str]) -> dict[str, str]:
    """The only variables that an agent and its commands get from the user."""
    return {
        name: value for name, value in environment.items() if name in AGENT_VARIABLES
    }


def require_sandbox() -> None:
    system = platform.system()
    if system not in PROBES:
        raise FactoryError(f"The sandbox is not available on {system}.")
    for probe in PROBES[system]:
        try:
            result = run(probe, Path("/"))
        except OSError as error:
            raise FactoryError(
                f"The sandbox is not available: {probe[0]} cannot start: {error}"
            ) from error
        if result.code != 0:
            raise FactoryError(
                f"The sandbox is not available: {probe[0]} failed: "
                f"{result.errors.strip()}"
            )
