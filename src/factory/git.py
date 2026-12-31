"""Every Git and GitHub action of the factory. The agents have none."""

import json
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import NotRequired, TypedDict, cast

from factory.errors import FactoryError
from factory.process import Result, run

BRANCH_PREFIX = "feature/"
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

    def config(self, key: str) -> str:
        return self.git("config", "--get", key, check=False).output.strip()

    def clone_to(self, path: Path) -> None:
        """A clone with the origin, the author and the hooks of this repo.

        It has the base checked out, and it only exists once it is complete.
        """
        partial = path.with_name(f"{path.name}.partial")
        if partial.exists():
            shutil.rmtree(partial)
        partial.mkdir(parents=True)
        clone = Repo(partial)
        clone.git("init", "--quiet")
        url = self.git("remote", "get-url", "origin").output.strip()
        clone.git("remote", "add", "origin", self.absolute_url(url))
        for key in ("user.name", "user.email"):
            if value := self.config(key):
                clone.git("config", key, value)
        if pushurl := self.config("remote.origin.pushurl"):
            clone.git("config", "remote.origin.pushurl", self.absolute_url(pushurl))
        hooks = self.git("rev-parse", "--path-format=absolute", "--git-path", "hooks")
        clone.git("config", "core.hooksPath", hooks.output.strip())
        clone.git("fetch", "--quiet", "origin")
        clone.git("switch", "--quiet", "--detach", f"origin/{clone.base_branch()}")
        partial.rename(path)

    def absolute_url(self, url: str) -> str:
        """A relative folder is relative to this repo, not to its clone."""
        return url if ":" in url else str((self.path / url).resolve())

    def base_branch(self) -> str:
        """`develop` if the repo has it, or else the default branch of origin."""
        if "develop" in self.remote_branches():
            return "develop"
        head = self.git("ls-remote", "--symref", "origin", "HEAD").output
        for line in head.splitlines():
            if line.startswith("ref: refs/heads/"):
                return line.removeprefix("ref: refs/heads/").split("\t")[0]
        raise FactoryError(f"The origin of {self.path.name} has no default branch.")

    def remote_branches(self) -> set[str]:
        listed = self.git("ls-remote", "--heads", "origin").output
        return {line.split("\trefs/heads/")[1] for line in listed.splitlines()}

    def known_branches(self) -> set[str]:
        """The branches of this repo and of its origin."""
        local = self.git(
            "for-each-ref",
            "--format=%(refname)",
            "refs/heads",
            "refs/remotes/origin",
        ).output.splitlines()
        names = {
            name.removeprefix("refs/heads/").removeprefix("refs/remotes/origin/")
            for name in local
        }
        return names | self.remote_branches()

    def create_branch(self, ticket: str, home: "Repo") -> tuple[str, str]:
        """Creates it in this clone of `home`, from the remote base."""
        base = self.base_branch()
        self.git("fetch", "--quiet", "origin")
        taken = home.known_branches()
        name = f"{BRANCH_PREFIX}{ticket.lower()}"
        branch, number = name, 2
        while branch in taken:
            branch, number = f"{name}-{number}", number + 1
        # A repeated step finds the branch of its first attempt in the clone
        self.git("switch", "--quiet", "--no-track", "-C", branch, f"origin/{base}")
        return base, branch

    def ref(self, name: str) -> str:
        """The commit of a ref, or an empty text when it does not exist."""
        found = self.git("rev-parse", "--verify", "--quiet", name, check=False)
        return found.output.strip()

    def has_checked_out(self, branch: str) -> bool:
        trees = self.git("worktree", "list", "--porcelain").output.splitlines()
        return f"branch refs/heads/{branch}" in trees

    def is_ancestor(self, old: str, new: str) -> bool:
        return self.git("merge-base", "--is-ancestor", old, new, check=False).code == 0

    def bring(self, source: Path, ref: str) -> None:
        """Copies the commits of a ref of another repo, without moving anything."""
        self.git("fetch", "--quiet", "--no-tags", str(source), ref)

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
    """The branch of a run, in its clone.

    Every action first checks that it is checked out there. `home` is the repo of
    the user, which never gets its checkout touched.
    """

    repo: Repo
    base: str
    branch: str
    home: Repo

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

    def publish(self) -> str:
        """Brings the branch to the repo of the user and pushes it from there.

        A local branch that cannot move without touching the checkout or losing
        commits stays as it is: the clone pushes, and the warning says so.
        """
        if not self.branch.startswith(BRANCH_PREFIX):
            raise FactoryError(f"{self.branch} is not a branch of the factory.")
        head = self.head()
        ref = f"refs/heads/{self.branch}"
        refspec = f"{ref}:{ref}"
        self.home.bring(self.repo.path, ref)
        old = self.home.ref(ref)
        kept = ""
        if self.home.has_checked_out(self.branch):
            kept = "it is checked out"
        elif old and not self.home.is_ancestor(old, head):
            kept = "it has commits of its own"
        if kept:
            self.repo.git("push", "origin", refspec)
            tracking = f"{ref}:refs/remotes/origin/{self.branch}"
            self.home.git("fetch", "--quiet", "--no-tags", "origin", tracking)
        else:
            self.home.git("update-ref", ref, head, old)
            self.home.git("push", "--set-upstream", "origin", refspec)
        # What the pull request has, so that only later work goes to a stash
        self.repo.git("update-ref", f"refs/remotes/origin/{self.branch}", head)
        if not kept:
            return ""
        return (
            f"The local branch {self.branch} of {self.home.path.name} was not "
            f"moved, because {kept}. The commit {head[:7]} is in "
            f"origin/{self.branch}."
        )

    def open_pull_request(self, title: str, body: str, *, draft: bool = False) -> str:
        return self.home.open_pull_request(
            self.base, self.branch, f"🤖 {title}", body, draft=draft
        )

    def head(self) -> str:
        self.verify()
        return self.repo.git("rev-parse", "HEAD").output.strip()

    def abandon(self, message: str) -> None:
        """Leaves the work that never was delivered in a stash of the user.

        That includes a commit that did not get to the pull request.
        """
        head = self.head()
        ref = f"refs/heads/{self.branch}"
        published = self.repo.ref(f"refs/remotes/origin/{self.branch}")
        delivered = published or self.repo.ref(self.remote_base)
        if head != delivered:
            # The local branch got that commit before its push failed
            if (
                published
                and self.home.ref(ref) == head
                and not self.home.has_checked_out(self.branch)
            ):
                self.home.git("update-ref", ref, published, head)
            self.repo.git("reset", "--soft", delivered)
        if self.repo.git("status", "--porcelain").output.strip():
            self.repo.git("stash", "push", "--include-untracked", "-m", message)
        # A repeated step finds the stash in the clone, maybe already copied
        if stash := self.repo.ref("refs/stash"):
            kept = self.home.git("stash", "list", "--format=%H").output.split()
            if stash not in kept:
                self.home.bring(self.repo.path, "refs/stash")
                self.home.git("stash", "store", "-m", message, stash)


def secret_files(names: list[str]) -> list[str]:
    return [
        name
        for name in names
        if (file := PurePosixPath(name).name).startswith(".env")
        and file != ".envrc"
        and not file.endswith(SAFE_ENV_SUFFIXES)
    ]
