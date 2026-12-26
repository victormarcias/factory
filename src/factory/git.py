"""Every Git and GitHub action of the factory. The agents have none."""

import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import cast

from factory.errors import FactoryError
from factory.process import Result, run

BRANCH_PREFIX = "feature/"
# Gitflow branches that never are the base of a change
TEMPORARY_PREFIXES = (BRANCH_PREFIX, "release/", "hotfix/")
SAFE_ENV_SUFFIXES = (".example", ".sample", ".template")


@dataclass(frozen=True)
class Repo:
    path: Path

    def git(self, *arguments: str, check: bool = True) -> Result:
        result = run(["git", *arguments], self.path)
        if check and result.code != 0:
            detail = (result.errors + result.output).strip()[-2000:]
            raise FactoryError(f"git {arguments[0]} failed: {detail}")
        return result

    def require_ready(self) -> str:
        """Returns the checked-out branch, or stops if work could be lost."""
        if self.git("status", "--porcelain").output.strip():
            raise FactoryError(f"{self.path.name} has uncommitted changes.")
        branch = self.git("branch", "--show-current").output.strip()
        if not branch:
            raise FactoryError(f"{self.path.name} has no branch checked out.")
        if branch != "develop" and self.branch_exists("develop"):
            raise FactoryError(f"{self.path.name} is on {branch}. Check out develop.")
        if branch.startswith(TEMPORARY_PREFIXES):
            raise FactoryError(
                f"{self.path.name} is on {branch}. Check out the base branch first."
            )
        return branch

    def create_branch(self, ticket: str) -> tuple[str, str]:
        """Starts from the remote base, so the PR has no unpushed commits."""
        base = self.require_ready()
        self.git("fetch", "origin", base)
        name = f"{BRANCH_PREFIX}{ticket.lower()}"
        branch, number = name, 2
        while self.branch_exists(branch):
            branch, number = f"{name}-{number}", number + 1
        self.git("switch", "--no-track", "-c", branch, f"origin/{base}")
        return base, branch

    def branch_exists(self, branch: str) -> bool:
        names = self.git(
            "for-each-ref",
            "--format=%(refname)",
            f"refs/heads/{branch}",
            f"refs/remotes/origin/{branch}",
        )
        return bool(names.output.strip())

    def require_branch(self, branch: str) -> None:
        current = self.git("branch", "--show-current").output.strip()
        if current != branch:
            raise FactoryError(
                f"{self.path.name} is on {current or 'no branch'}, not on {branch}."
            )

    def stage_all(self) -> None:
        self.git("add", "--all")

    def staged_files(self) -> list[str]:
        output = self.git("diff", "--cached", "--name-only", "-z").output
        return [name for name in output.split("\0") if name]

    def staged_diff(self) -> str:
        return self.git("diff", "--cached", "--no-ext-diff", "--no-color").output

    def run_commit_hook(self) -> Result:
        return self.git("hook", "run", "--ignore-missing", "pre-commit", check=False)

    def commit(self, message: str) -> None:
        self.stage_all()
        if self.staged_files():
            self.git("commit", "-m", message)

    def push(self, branch: str) -> None:
        if not branch.startswith(BRANCH_PREFIX):
            raise FactoryError(f"{branch} is not a branch of the factory.")
        self.git("push", "origin", f"refs/heads/{branch}:refs/heads/{branch}")

    def stash(self, message: str) -> None:
        if self.git("status", "--porcelain").output.strip():
            self.git("stash", "push", "--include-untracked", "-m", message)

    def switch(self, branch: str) -> None:
        self.git("switch", branch)

    def open_pull_request(self, base: str, branch: str, title: str, body: str) -> str:
        found = self.gh(
            "pr", "list", "--head", branch, "--state", "open", "--json", "url"
        )
        existing = cast(list[dict[str, str]], json.loads(found or "[]"))
        if existing:
            return existing[0]["url"]
        created = self.gh(
            "pr",
            "create",
            f"--base={base}",
            f"--head={branch}",
            f"--title={title}",
            f"--body={body}",
        )
        return created.splitlines()[-1]

    def gh(self, *arguments: str) -> str:
        try:
            result = run(["gh", *arguments], self.path)
        except FileNotFoundError as error:
            raise FactoryError("The GitHub CLI (gh) is not installed.") from error
        if result.code != 0:
            raise FactoryError(f"gh failed: {result.errors.strip()[-2000:]}")
        return result.output.strip()


def secret_files(names: list[str]) -> list[str]:
    return [
        name
        for name in names
        if (file := PurePosixPath(name).name).startswith(".env")
        and file != ".envrc"
        and not file.endswith(SAFE_ENV_SUFFIXES)
    ]
