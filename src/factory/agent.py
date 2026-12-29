"""Calls the coding agent CLI, one new session per call."""

import json
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from pydantic import BaseModel, ValidationError

from factory.errors import FactoryError
from factory.process import run

READ_TOOLS = ("Read", "Glob", "Grep")
WRITE_TOOLS = ("Edit", "Write")
# The only Git command of an agent that changes something
REMOVE_RULE = "Bash(git rm *)"
DENIED = (
    "Read(**/.env)",
    "Read(**/.env.*)",
    "Read(**/.cv-secret)",
    "Edit(**/.git/**)",
    "Bash(gh *)",
)


@dataclass(frozen=True)
class Script:
    """The only command of an agent that reads and runs, with its time limit."""

    command: str
    timeout: float


@dataclass(frozen=True)
class Answer[T: BaseModel]:
    value: T
    cost_usd: float


class Agent(Protocol):
    def __call__[T: BaseModel](
        self,
        prompt: str,
        schema: type[T],
        *,
        model: str,
        folder: Path,
        repo: Path,
        commands: Sequence[str] | None = None,
        script: Script | None = None,
    ) -> Answer[T]:
        """Without commands the agent only reads. With them it also edits.

        With a script it reads, and runs that command and no other.
        """
        ...


@dataclass(frozen=True)
class CliAgent:
    timeout: float

    def __call__[T: BaseModel](
        self,
        prompt: str,
        schema: type[T],
        *,
        model: str,
        folder: Path,
        repo: Path,
        commands: Sequence[str] | None = None,
        script: Script | None = None,
    ) -> Answer[T]:
        arguments = build_arguments(schema, model, repo, commands, script)
        try:
            result = run(arguments, folder, text=prompt, timeout=self.timeout)
        except FileNotFoundError as error:
            raise FactoryError(f"Cannot start the agent: {error}") from error
        except subprocess.TimeoutExpired as error:
            raise FactoryError("The agent ran out of time.") from error
        return parse_answer(result.output, result.errors, schema)


def build_arguments(
    schema: type[BaseModel],
    model: str,
    repo: Path,
    commands: Sequence[str] | None,
    script: Script | None = None,
) -> list[str]:
    tools: list[str] = list(READ_TOOLS)
    allowed: list[str] = list(READ_TOOLS)
    if commands is not None:
        tools += [*WRITE_TOOLS, "Bash"]
        allowed += [*WRITE_TOOLS, REMOVE_RULE]
        for command in commands:
            allowed += [f"Bash({command})", f"Bash({command} *)"]
    settings: dict[str, object] = {}
    if script:
        tools.append("Bash")
        allowed.append(f"Bash({script.command} *)")
        # The script stops a slow command and records it before the agent does
        limit = str(int((script.timeout + 60) * 1000))
        settings["env"] = {
            "BASH_DEFAULT_TIMEOUT_MS": limit,
            "BASH_MAX_TIMEOUT_MS": limit,
        }
    settings["permissions"] = {"allow": allowed, "deny": list(DENIED)}
    return [
        "claude",
        "--print",
        # The user's own settings allow every command, so they are left out
        "--restricted",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--permission-mode=dontAsk",
        "--output-format=json",
        f"--model={model}",
        f"--tools={','.join(tools)}",
        f"--settings={json.dumps(settings)}",
        f"--add-dir={repo}",
        f"--json-schema={json.dumps(schema.model_json_schema())}",
    ]


def parse_answer[T: BaseModel](output: str, errors: str, schema: type[T]) -> Answer[T]:
    try:
        parsed: object = json.loads(output)
    except json.JSONDecodeError as error:
        detail = (errors or output).strip()[-2000:]
        raise FactoryError(f"The agent failed: {detail}") from error
    if not isinstance(parsed, dict):
        raise FactoryError("The agent returned an unknown format.")
    data = cast(dict[str, object], parsed)
    if data.get("is_error") or data.get("structured_output") is None:
        reason = data.get("result") or data.get("subtype")
        raise FactoryError(f"The agent failed: {reason}")
    try:
        value = schema.model_validate(data["structured_output"])
    except ValidationError as error:
        raise FactoryError(f"The agent broke the format: {error}") from error
    cost = data.get("total_cost_usd")
    return Answer(value, float(cost) if isinstance(cost, int | float) else 0.0)
