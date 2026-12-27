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


@dataclass(frozen=True)
class RunBranch:
    """The branch of a run. Every action first checks that it is checked out."""

    repo: Repo
    base: str
    branch: str

    def verify(self) -> None:
        current = self.repo.git("branch", "--show-current").output.strip()
        if current != self.branch:
            raise FactoryError(
                f"{self.repo.path.name} is on {current or 'no branch'}, "
                f"not on {self.branch}."
            )

    def stage(self) -> None:
        self.verify()
        self.repo.git("add", "--all")

    def staged_files(self) -> list[str]:
        self.verify()
        output = self.repo.git("diff", "--cached", "--name-only", "-z").output
        return [name for name in output.split("\0") if name]

    def staged_diff(self) -> str:
        self.verify()
        return self.repo.git("diff", "--cached", "--no-ext-diff", "--no-color").output

    def run_commit_hook(self) -> Result:
        self.verify()
        return self.repo.git(
            "hook", "run", "--ignore-missing", "pre-commit", check=False
        )

    def commit(self, message: str) -> None:
        self.stage()
        if self.staged_files():
            self.repo.git("commit", "-m", message)

    def push(self) -> None:
        if not self.branch.startswith(BRANCH_PREFIX):
            raise FactoryError(f"{self.branch} is not a branch of the factory.")
        self.verify()
        refspec = f"refs/heads/{self.branch}:refs/heads/{self.branch}"
        self.repo.git("push", "origin", refspec)

    def deliver(self, title: str, body: str) -> str:
        """Commits, pushes, opens the pull request and returns to the base."""
        self.commit(title)
        self.push()
        url = self.repo.open_pull_request(self.base, self.branch, f"🤖 {title}", body)
        self.repo.git("switch", self.base)
        return url

    def abandon(self, message: str) -> None:
        """Stashes the work and returns to the base."""
        self.verify()
        if self.repo.git("status", "--porcelain").output.strip():
            self.repo.git("stash", "push", "--include-untracked", "-m", message)
        self.repo.git("switch", self.base)


def secret_files(names: list[str]) -> list[str]:
    return [
        name
        for name in names
        if (file := PurePosixPath(name).name).startswith(".env")
        and file != ".envrc"
        and not file.endswith(SAFE_ENV_SUFFIXES)
    ]
