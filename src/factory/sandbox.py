"""The limits of the worker: what it writes, reads and connects to."""

from collections.abc import Mapping, Sequence
from pathlib import Path

SECRETS = (
    "//**/.env",
    "//**/.env.*",
    "//**/.cv-secret",
    "~/.ssh/**",
    "~/.aws/**",
    "~/.gnupg/**",
    "~/.config/gh/**",
    "~/.config/git/credentials",
    "~/.git-credentials",
    "~/.netrc",
    "~/.npmrc",
    "~/Library/Keychains/**",
)
# The only variables of the user that an agent and its commands get
AGENT_VARIABLES = {
    *("PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "TZ", "TMPDIR"),
    *("LANG", "LC_ALL", "LC_CTYPE"),
    # The folder and the certificates of the agent CLI. Its session is never here:
    # the commands of the worker could write it in the repo
    *("CLAUDE_CONFIG_DIR", "NODE_EXTRA_CA_CERTS"),
}


def agent_environment(user: Mapping[str, str], scratch: Path) -> dict[str, str]:
    """The package caches go to a temporary folder, which the sandbox writes."""
    return {
        **{name: value for name, value in user.items() if name in AGENT_VARIABLES},
        "UV_CACHE_DIR": f"{scratch}/uv",
        "npm_config_cache": f"{scratch}/npm",
        "PIP_CACHE_DIR": f"{scratch}/pip",
        # The sandbox of macOS has no access to the certificates of the system
        "PIP_USE_DEPRECATED": "legacy-certs",
    }


def sandbox_settings(
    repo: Path, scratch: Path, domains: Sequence[str]
) -> dict[str, object]:
    """Every command runs without asking, and none can leave the sandbox.

    The sandbox also applies the `Read` rules of the permissions.
    """
    return {
        "enabled": True,
        "autoAllowBashIfSandboxed": True,
        "allowUnsandboxedCommands": False,
        "failIfUnavailable": True,
        "filesystem": {
            "allowWrite": [str(repo), str(scratch)],
            "denyWrite": [str(repo / ".git")],
        },
        "network": {"allowedDomains": list(domains)},
    }
