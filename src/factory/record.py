"""The record of the commands of a check, and the script that the tester runs.

`python -m factory.record <record> <folder> '<command>'` runs one command and
writes its result in the record. The code decides from that record.
"""

import fcntl
import shlex
import sys
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from factory.checks import OUTPUT_LIMIT, describe, execute, invalid_command
from factory.programs import refused_program

# Exit code of a command that has no result yet
UNFINISHED = -1


class CommandRun(BaseModel):
    folder: str
    command: str
    code: int = UNFINISHED
    output: str = "It did not finish."

    def matches(self, folder: Path, command: str) -> bool:
        try:
            words = shlex.split(command)
        except ValueError:
            return False
        return self.folder == str(folder) and shlex.split(self.command) == words

    @property
    def failure(self) -> str:
        return describe(f"`{self.command}`", self.output) if self.code else ""


class Content(BaseModel):
    # The script runs commands only inside this folder
    scope: str
    timeout: float
    runs: list[CommandRun] = []


@dataclass(frozen=True)
class Record:
    path: Path

    @classmethod
    def create(cls, path: Path, scope: Path, timeout: float) -> "Record":
        content = Content(scope=str(scope.resolve()), timeout=timeout)
        path.write_text(content.model_dump_json())
        return cls(path)

    @contextmanager
    def locked(self) -> Generator[Content]:
        """The tester may run several commands at once."""
        with self.path.open("r+") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            content = Content.model_validate_json(file.read())
            yield content
            file.seek(0)
            file.truncate()
            file.write(content.model_dump_json())

    def read(self) -> Content:
        with self.locked() as content:
            return content

    def find(self, folder: Path, command: str) -> CommandRun | None:
        folder = folder.resolve()
        return next((r for r in self.read().runs if r.matches(folder, command)), None)

    def run(self, folder: Path, command: str) -> CommandRun:
        """Runs a command once: a repeated one gets the first result."""
        folder = folder.resolve()
        with self.locked() as content:
            for done in content.runs:
                if done.matches(folder, command):
                    return done
            entry = CommandRun(folder=str(folder), command=command)
            position = len(content.runs)
            # Written first: a script that is killed leaves a failure
            content.runs.append(entry)
        code, output = execute(command, folder, content.timeout)
        entry = entry.model_copy(
            update={"code": code, "output": output.strip()[-OUTPUT_LIMIT:]}
        )
        with self.locked() as content:
            content.runs[position] = entry
        return entry

    def run_until_failure(self, folder: Path, commands: Sequence[str]) -> None:
        for command in commands:
            if self.run(folder, command).code:
                return

    def failure(self) -> str:
        """Every failed command, or an empty text when all of them passed."""
        return "\n\n".join(r.failure for r in self.read().runs if r.code)


def main(arguments: Sequence[str] | None = None) -> int:
    given = sys.argv[1:] if arguments is None else arguments
    if len(given) != 3:
        print("Use: <record> <folder> '<command>', the command in one argument.")
        return 2
    path, folder, command = given
    record = Record(Path(path))
    scope = Path(record.read().scope)
    target = (scope / folder).resolve()
    if problem := invalid_command(command):
        print(f"Refused: {problem}")
        return 2
    if not target.is_relative_to(scope) or not target.is_dir():
        print(f"Refused: {folder} is not a folder inside {scope}.")
        return 2
    if problem := refused_program(command, target, scope):
        print(f"Refused: {problem}")
        return 2
    result = record.run(target, command)
    print(f"Exit code: {result.code}\n{result.output}")
    return 0 if result.code == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
