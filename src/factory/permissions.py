"""The permission handler of a worker that writes the skills of its repo.

The agent CLI protects that folder: only its permission handler can approve a
write there. The CLI starts this file as an MCP server over stdio and asks it
about every call that its rules do not allow. The commands of the sandbox do
not ask, so they cannot write there.
"""

import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from pydantic import BaseModel

# The skills of a repo, which the worker writes only when its spec names them
SKILLS = ".claude/skills"
SERVER, TOOL = "factory", "approve"
PROMPT_TOOL = f"mcp__{SERVER}__{TOOL}"
APPROVED_TOOLS = ("Edit", "Write")


class Message(BaseModel):
    id: int | str | None = None
    method: str = ""
    params: dict[str, object] = {}


def server_config(repo: Path) -> dict[str, object]:
    """Isolated, so that no file of the repo is imported outside the sandbox."""
    return {
        "mcpServers": {
            SERVER: {
                "type": "stdio",
                "command": sys.executable,
                "args": ["-I", "-m", "factory.permissions", str(repo)],
            }
        }
    }


def approves(repo: Path, tool: object, path: object) -> bool:
    """Only Edit and Write, on a file that really is in the skills of the repo."""
    if tool not in APPROVED_TOOLS or not isinstance(path, str):
        return False
    file = Path(path)
    if not file.is_absolute() or ".." in file.parts:
        return False
    # A link inside the folder, or the folder as a link, leads somewhere else
    return file.resolve().is_relative_to(repo.resolve() / SKILLS)


def as_object(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def decision(repo: Path, request: Mapping[str, object]) -> dict[str, object]:
    call = as_object(request.get("input"))
    if approves(repo, request.get("tool_name"), call.get("file_path")):
        return {"behavior": "allow", "updatedInput": call}
    return {"behavior": "deny", "message": "The factory does not allow this."}


def reply(repo: Path, message: Message) -> dict[str, object]:
    """The part of the MCP protocol that a server with one tool needs."""
    match message.method:
        case "initialize":
            return {
                "result": {
                    "protocolVersion": message.params.get("protocolVersion"),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER, "version": "1"},
                }
            }
        case "tools/list":
            tool = {"name": TOOL, "inputSchema": {"type": "object"}}
            return {"result": {"tools": [tool]}}
        case "tools/call":
            request = as_object(message.params.get("arguments"))
            text = json.dumps(decision(repo, request))
            return {"result": {"content": [{"type": "text", "text": text}]}}
        case "ping":
            return {"result": {}}
        case _:
            return {"error": {"code": -32601, "message": "Unknown method"}}


def main() -> None:
    repo = Path(sys.argv[1])
    for line in sys.stdin:
        message = Message.model_validate_json(line)
        # A notification has no id and gets no answer
        if message.id is None:
            continue
        answer = {"jsonrpc": "2.0", "id": message.id, **reply(repo, message)}
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    main()
