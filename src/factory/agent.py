"""Calls the coding agent CLI, one new session per call."""

import json
import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol, cast

from pydantic import BaseModel, ValidationError

from factory.errors import FactoryError
from factory.permissions import PROMPT_TOOL, server_config
from factory.process import run
from factory.sandbox import SECRETS, agent_environment, sandbox_settings

READ_TOOLS = ("Read", "Glob", "Grep")
WRITE_TOOLS = ("Edit", "Write")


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
        domains: Sequence[str] | None = None,
        effort: str = "",
        skills: bool = False,
    ) -> Answer[T]:
        """Without domains the agent only reads. With them it edits and runs.

        Without an effort, the call has the one of the agent. With `skills`, an
        agent that edits also changes the skills of the repo with Edit and Write.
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
        domains: Sequence[str] | None = None,
        effort: str = "",
        skills: bool = False,
    ) -> Answer[T]:
        try:
            with TemporaryDirectory(prefix="factory-") as name:
                scratch = Path(name).resolve()
                result = run(
                    build_arguments(
                        schema, model, repo, scratch, domains, effort, skills=skills
                    ),
                    folder,
                    text=prompt,
                    timeout=self.timeout,
                    environment=agent_environment(os.environ, scratch),
                )
        except FileNotFoundError as error:
            raise FactoryError(f"Cannot start the agent: {error}") from error
        except subprocess.TimeoutExpired as error:
            raise FactoryError("The agent ran out of time.") from error
        return parse_answer(result.output, result.errors, schema)


def build_arguments(
    schema: type[BaseModel],
    model: str,
    repo: Path,
    scratch: Path,
    domains: Sequence[str] | None,
    effort: str = "",
    *,
    skills: bool = False,
) -> list[str]:
    tools: list[str] = list(READ_TOOLS)
    allowed: list[str] = list(READ_TOOLS)
    denied = [f"Read({path})" for path in SECRETS]
    settings: dict[str, object] = {}
    if domains is not None:
        tools += [*WRITE_TOOLS, "Bash"]
        # A rule with two slashes is an absolute path
        allowed += [f"Edit(/{repo}/**)", f"Edit(/{scratch}/**)"]
        denied += [f"Edit(/{repo}/.git/**)"]
        settings["sandbox"] = sandbox_settings(repo, scratch, domains)
    settings["permissions"] = {"allow": allowed, "deny": denied}
    # `dontAsk` denies without asking anyone. With a handler, the CLI asks it in
    # place of a person, and it denies all but the skills
    handled = skills and domains is not None
    handler = [
        f"--permission-prompt-tool={PROMPT_TOOL}",
        f"--mcp-config={json.dumps(server_config(repo))}",
    ]
    return [
        "claude",
        "--print",
        # The user's own settings allow every command, so they are left out
        "--restricted",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        f"--permission-mode={'manual' if handled else 'dontAsk'}",
        *(handler if handled else []),
        "--output-format=json",
        f"--model={model}",
        *([f"--effort={effort}"] if effort else []),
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
