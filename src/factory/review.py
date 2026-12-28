"""Waits for the PR Agent review of a pushed commit and reads its findings."""

import re
from collections.abc import Callable
from pathlib import Path

from factory.errors import FactoryError
from factory.git import Comment, Repo
from factory.models import Finding

REVIEW_TIMEOUT = 15 * 60
POLL_SECONDS = 15
USES_PR_AGENT = re.compile(
    r"^\s*(?:-\s*)?uses:\s*\S*pr-agent", re.MULTILINE | re.IGNORECASE
)

GUIDE = "## PR Reviewer Guide"
SUGGESTIONS = "## PR Code Suggestions"
INLINE = "**Suggestion:**"
# A finding of the main review that PR Agent posts on its line
KEY_ISSUE = "<!-- pr-agent-key-issue-location:"

FENCE = re.compile(
    r"^[ \t]*(`{3,})[^\n]*\n.*?^[ \t]*\1[ \t]*$", re.MULTILINE | re.DOTALL
)
MASK = re.compile("\0(\\d+)\0")
ROW = re.compile(r"<tr><td>(.*?)</td></tr>", re.DOTALL)
ENTRY = re.compile(r"^(?=<details><summary>|<a href=|<strong>)", re.MULTILINE)
TAG = re.compile(r"</?(?:details|summary|a)\b[^>]*>")
TABLE_SUGGESTION = re.compile(
    r"<details><summary>(?!Suggestion importance)(.*?)</summary>\s*___\s*"
    r"(.*?)(?=<details><summary>Suggestion importance|</details>)",
    re.DOTALL,
)


def pr_agent_workflows(repo: Path) -> list[str]:
    """The file names of the workflows that use PR Agent."""
    folder = repo / ".github" / "workflows"
    return sorted(
        file.name
        for file in folder.glob("*")
        if file.suffix in {".yml", ".yaml"}
        and USES_PR_AGENT.search(file.read_text(errors="replace"))
    )


def plain(text: str) -> str:
    text = text.replace("<strong>", "**").replace("</strong>", "**")
    text = text.replace("<br>", "\n").replace("&nbsp;", " ")
    return re.sub(r"\n{3,}", "\n\n", TAG.sub("", text)).strip()


def guide_findings(body: str) -> list[str]:
    """The security concerns and the focus areas of the main review."""
    if "<table>" not in body:
        raise FactoryError("The PR Agent review has an unknown format.")
    fences: list[str] = []

    def mask(match: re.Match[str]) -> str:
        # The code of a finding may hold the same tags as the review
        fences.append(match[0])
        return f"\0{len(fences) - 1}\0"

    findings: list[str] = []
    for row in ROW.findall(FENCE.sub(mask, body)):
        title, _, rest = row.partition("</strong>")
        if "<strong>Security concerns" in title:
            findings.append(f"Security concerns:\n{plain(rest)}")
        elif "<strong>Recommended focus areas" in title:
            entries = ENTRY.split(rest.replace("<br><br>", "", 1))
            findings += [text for entry in entries if (text := plain(entry))]
    return [MASK.sub(lambda m: fences[int(m[1])], finding) for finding in findings]


def table_findings(body: str) -> list[str]:
    current = body.split("Previous suggestions")[0]
    return [
        plain(f"{title}\n\n{detail}")
        for title, detail in TABLE_SUGGESTION.findall(current)
    ]


def read_findings(
    comments: list[Comment], inline: list[Comment], head: str, since: str
) -> list[Finding] | None:
    """None while the main review of the commit is missing."""

    def latest(header: str) -> str | None:
        bodies = [
            comment["body"]
            for comment in sorted(comments, key=lambda c: c["updated_at"])
            if comment["user"]["type"] == "Bot"
            and comment["body"].startswith(header)
            and comment["updated_at"] >= since
        ]
        return bodies[-1] if bodies else None

    guide = latest(GUIDE)
    if guide is None:
        return None
    found: list[tuple[str, int | None]] = [
        (text, None)
        for text in guide_findings(guide) + table_findings(latest(SUGGESTIONS) or "")
    ]
    found += [
        (
            f"{comment.get('path')}:{comment.get('original_line')}\n{comment['body']}",
            comment["id"],
        )
        for comment in inline
        if comment["user"]["type"] == "Bot"
        and (comment["body"].startswith(INLINE) or KEY_ISSUE in comment["body"])
        and comment.get("original_commit_id") == head
    ]
    return [
        Finding(id=number, text=text, comment_id=comment_id)
        for number, (text, comment_id) in enumerate(found, 1)
    ]


def wait_for_review(
    repo: Repo,
    url: str,
    head: str,
    workflows: list[str],
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> list[Finding]:
    """The findings of the review of `head`. Older reviews do not count."""
    deadline = clock() + REVIEW_TIMEOUT
    number = url.rstrip("/").rsplit("/", 1)[-1]
    while True:
        runs = [r for name in workflows for r in repo.workflow_runs(name, head)]
        if runs and all(r["status"] == "completed" for r in runs):
            passed = [r["createdAt"] for r in runs if r["conclusion"] == "success"]
            if not passed:
                raise FactoryError("The PR Agent review failed.")
            findings = read_findings(
                repo.issue_comments(number),
                repo.review_comments(number),
                head,
                min(passed),
            )
            if findings is not None:
                return findings
        if clock() >= deadline:
            minutes = REVIEW_TIMEOUT // 60
            raise FactoryError(
                f"The PR Agent review did not arrive in {minutes} minutes."
            )
        sleep(POLL_SECONDS)
