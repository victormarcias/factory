"""The state of a run, as its page and its log show it."""

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from factory.journal import Journal, stage_of


def pr_link(url: str) -> str:
    """The pull request in the review tool."""
    parts = urlsplit(url)
    if parts.netloc != "github.com":
        return url
    return urlunsplit(parts._replace(netloc="linear.review"))


def first_sentence(text: str) -> str:
    """The text in its shortest form, for the header of the page."""
    return re.split(r"(?<=[.!?])\s", " ".join(text.split()), maxsplit=1)[0]


def page_state(
    journal: Journal,
    ticket: str,
    ticket_url: str,
    values: Mapping[str, Any],
    next_nodes: tuple[str, ...],
    status: str,
    reason: str,
    pause: object,
) -> dict[str, object]:
    """Takes the values of the run as they are saved, also by older versions."""
    steps = journal.steps(ticket)
    urls = [step["url"] for step in steps if step["url"]]
    spec: Mapping[str, str] = values.get("spec") or {}
    return {
        "ticket": ticket,
        "ticket_link": ticket_url.replace("{ticket}", ticket),
        "title": spec.get("title", ""),
        "summary": first_sentence(spec.get("summary", "")),
        "run": journal.run_id(ticket),
        "status": status,
        # Where the run is now. Empty when it ended
        "stage": stage_of(next_nodes[0]) if next_nodes else "",
        "ended": status not in {"running", "waiting", "stopped"},
        "reason": reason,
        "iteration": values.get("iteration", 0),
        "limit": values.get("limit", 0),
        "pr_link": pr_link(urls[-1]) if urls else "",
        "steps": steps,
        "pause": pause,
    }
