"""Runs programs without a shell and with a clean environment."""

import os
import signal
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

# An API key would bill the agent apart from the subscription. The rest belong
# to the session or the virtual environment that started the factory.
DROPPED_VARIABLES = {
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDECODE",
    "VIRTUAL_ENV",
}


@dataclass(frozen=True)
class Result:
    code: int
    output: str
    errors: str


def clean_environment() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in DROPPED_VARIABLES}


def run(
    arguments: Sequence[str],
    folder: Path,
    *,
    text: str = "",
    timeout: float | None = None,
    environment: Mapping[str, str] | None = None,
) -> Result:
    """Raises OSError if the program is missing, and TimeoutExpired."""
    process = subprocess.Popen(
        arguments,
        cwd=folder,
        env=clean_environment() if environment is None else environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    try:
        output, errors = process.communicate(text, timeout=timeout)
    except BaseException:
        # The children of the program hold the pipes open, so all of them go
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate()
        raise
    return Result(process.returncode, output, errors)
