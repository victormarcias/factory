"""Every Git and GitHub action of the factory.

The only Git command of an agent that changes something is the `git rm` of the
worker.
"""

import json
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import NotRequired, TypedDict, cast

from factory.errors import FactoryError
from factory.process import Result, run

BRANCH_PREFIX = "feature/"
# Gitflow branches that never are the base of a change
TEMPORARY_PREFIXES = (BRANCH_PREFIX, "release/", "hotfix/")
SAFE_ENV_SUFFIXES = (".example", ".sample", ".template")


class WorkflowRun(TypedDict):
    status: str
    conclusion: str
    createdAt: str


class User(TypedDict):
    type: str


class Comment(TypedDict):
    """A comment of a pull request. The last fields belong to the inline ones."""

    id: int
    user: User
    body: str
    updated_at: str
    path: NotRequired[str]
    original_line: NotRequired[int | None]
    original_commit_id: NotRequired[str]
    in_reply_to_id: NotRequired[int]


class Thread(TypedDict):
    """A review thread of a pull request."""

    id: str
    isResolved: bool
    # Its first comment
    comments: dict[str, list[dict[str, int]]]


class ThreadPage(TypedDict):
    data: dict[str, dict[str, dict[str, dict[str, list[Thread]]]]]


THREADS_QUERY = """\
query($owner: String!, $repo: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $endCursor) {
        pageInfo { hasNextPage endCursor }
        nodes { id isResolved comments(first: 1) { nodes { databaseId } } }
      }
    }
  }
}
"""
RESOLVE_MUTATION = """\
mutation($thread: ID!) {
  resolveReviewThread(input: {threadId: $thread}) { thread { isResolved } }
}
"""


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

    def open_pull_request(
        self, base: str, branch: str, title: str, body: str, *, draft: bool = False
    ) -> str:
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
            *(["--draft"] if draft else []),
        )
        return created.splitlines()[-1]

    def workflow_runs(self, workflow: str, commit: str) -> list[WorkflowRun]:
        found = self.gh(
            "run",
            "list",
            f"--workflow={workflow}",
            f"--commit={commit}",
            "--json",
            "status,conclusion,createdAt",
        )
        return cast(list[WorkflowRun], json.loads(found or "[]"))

    def issue_comments(self, number: str) -> list[Comment]:
        return self.comments(f"issues/{number}/comments")

    def review_comments(self, number: str) -> list[Comment]:
        return self.comments(f"pulls/{number}/comments")

    def comments(self, endpoint: str) -> list[Comment]:
        found = self.gh(
            "api", "--paginate", "--slurp", f"repos/{{owner}}/{{repo}}/{endpoint}"
        )
        pages = cast(list[list[Comment]], json.loads(found or "[]"))
        return [comment for page in pages for comment in page]

    def comment(self, url: str, body: str) -> None:
        self.gh("pr", "comment", url, f"--body={body}")

    def reply(self, number: str, comment_id: int, body: str) -> None:
        """Answers an inline comment in its thread."""
        thread = f"pulls/{number}/comments/{comment_id}/replies"
        self.gh("api", f"repos/{{owner}}/{{repo}}/{thread}", f"--raw-field=body={body}")

    def review_threads(self, number: str) -> dict[int, Thread]:
        """The threads of the pull request, by the id of their first comment."""
        found = self.gh(
            "api",
            "graphql",
            "--paginate",
            "--slurp",
            "-F",
            "owner={owner}",
            "-F",
            "repo={repo}",
            "-F",
            f"number={number}",
            f"--raw-field=query={THREADS_QUERY}",
        )
        pages = cast(list[ThreadPage], json.loads(found or "[]"))
        threads = [
            thread
            for page in pages
            for thread in page["data"]["repository"]["pullRequest"]["reviewThreads"][
                "nodes"
            ]
        ]
        return {t["comments"]["nodes"][0]["databaseId"]: t for t in threads}

    def resolve(self, thread_id: str) -> None:
        self.gh(
            "api",
            "graphql",
            f"--raw-field=thread={thread_id}",
            f"--raw-field=query={RESOLVE_MUTATION}",
        )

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

    @property
    def remote_base(self) -> str:
        return f"origin/{self.base}"

    def base_workflows(self) -> dict[str, str]:
        """The text of each workflow, as the base has it: the worker can't edit it."""
        folder = ".github/workflows/"
        listed = self.repo.git("ls-tree", "--name-only", "-z", self.remote_base, folder)
        return {
            name: self.repo.git("show", f"{self.remote_base}:{name}").output
            for name in listed.output.split("\0")
            if name.endswith((".yml", ".yaml"))
        }

    def stage(self) -> None:
        self.verify()
        self.repo.git("add", "--all")

    def staged_files(self) -> list[str]:
        self.verify()
        output = self.repo.git("diff", "--cached", "--name-only", "-z").output
        return [name for name in output.split("\0") if name]

    def staged_diff(self) -> str:
        """The whole change against the base, committed or only staged."""
        self.verify()
        return self.repo.git(
            "diff",
            "--cached",
            "--no-ext-diff",
            "--no-color",
            "--merge-base",
            self.remote_base,
        ).output

    def changed_files(self) -> list[str]:
        """The files of the whole change against the base."""
        self.verify()
        output = self.repo.git(
            "diff", "--cached", "--name-only", "-z", "--merge-base", self.remote_base
        ).output
        return [name for name in output.split("\0") if name]

    def snapshot(self) -> str:
        """Stages the working tree and returns the id of its tree."""
        self.stage()
        return self.repo.git("write-tree").output.strip()

    def changes(self, before: str, after: str) -> tuple[list[str], str]:
        """The files and the diff between two snapshots, without any secret."""
        self.verify()
        output = self.repo.git(
            "diff", "--name-only", "--no-renames", "-z", before, after
        ).output
        files = [name for name in output.split("\0") if name]
        secrets = secret_files(files)
        shown = [f":(literal){name}" for name in files if name not in secrets]
        if not shown:
            return files, ""
        diff = self.repo.git(
            "diff",
            "--no-renames",
            "--no-ext-diff",
            "--no-color",
            before,
            after,
            "--",
            *shown,
        ).output
        return files, diff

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
        self.repo.git("push", "--set-upstream", "origin", refspec)

    def deliver(self, title: str, body: str, *, draft: bool = False) -> str:
        """Commits, pushes and opens the pull request."""
        self.commit(title)
        self.push()
        return self.repo.open_pull_request(
            self.base, self.branch, f"🤖 {title}", body, draft=draft
        )

    def head(self) -> str:
        self.verify()
        return self.repo.git("rev-parse", "HEAD").output.strip()

    def leave(self) -> None:
        """Returns to the base."""
        self.verify()
        self.repo.git("switch", self.base)

    def abandon(self, message: str, pushed: str = "") -> None:
        """Stashes the work and returns to the base.

        `pushed` is the last commit of the pull request: a later one that never
        got there is unfinished work, and goes to the stash too.
        """
        if pushed and self.head() != pushed:
            self.repo.git("reset", "--soft", pushed)
        self.verify()
        if self.repo.git("status", "--porcelain").output.strip():
            self.repo.git("stash", "push", "--include-untracked", "-m", message)
        self.leave()


def secret_files(names: list[str]) -> list[str]:
    return [
        name
        for name in names
        if (file := PurePosixPath(name).name).startswith(".env")
        and file != ".envrc"
        and not file.endswith(SAFE_ENV_SUFFIXES)
    ]
