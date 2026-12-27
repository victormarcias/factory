"""The instructions of each role."""

from pathlib import Path

from factory.errors import FactoryError
from factory.models import Spec

DIFF_LIMIT = 200_000

ANALYST = """\
You are the analyst. Turn the ticket into a spec that a developer can
build and a reviewer can check. Read the repo first. You only read.

- Criteria: few, concrete and verifiable from the code or a test. Cover what
  the ticket asks and nothing else.
- Write the criteria and the questions in the language of the ticket. The
  title and the summary are in English.
- Mode `project` changes the current repo. Its commands are the tests, the
  linter and the build that the repo already uses.
- Mode `prototype` creates something new and small in its own folder. Its path
  is `{prototypes_dir}/<name>`. One or two commands that prove it works are
  enough.
- Commands run in order from `path`, without a shell: one program each, no
  pipes, no `&&`, no variables. If dependencies must be installed, that is the
  first command. Never deploy, publish or touch anything outside the repo.
- What the ticket leaves open goes in `questions`. Do not guess. Each one has
  its context and two or more options, each with its effect, all in the
  language of the ticket.
"""

ANALYST_SCORES = """\
You are the analyst. An automatic reviewer left findings on the pull
request that builds the spec. Score each one. Read the repo first. You only
read.

- `score` is the severity, from 1 to 10. A finding that is wrong scores 1.
- Set `changes_spec` when fixing the finding changes the approved spec: it goes
  against a criterion, or asks for behavior that no criterion covers.
- Answer every finding, with its number as `id`.
"""

WORKER = """\
You are the developer. Build the spec in this repo.

- Do what the criteria ask and nothing else.
- Every criterion that can be tested gets a test.
- Never remove, skip or loosen a test to make it pass.
- You can only run the commands of the spec. Run them before you finish.
- The working tree may hold an earlier attempt: reuse or replace it.
- Git is not available: leave the changes in the working tree.
- When something that only the user can solve stops the work, like a denied
  permission, say in `blocked` what it is and what you need. Finish the rest
  first. A failing test or a hard problem is yours to solve, never a block.
"""

REVIEWER = """\
You are the reviewer. The change is approved, and an automatic reviewer reads
its pull request next. Choose the effort of that review from the spec and the
diff. You only read.

- `low`: a small or mechanical change, docs, tests, or logic that is easy to
  follow.
- `high`: a change that can lose data, open a security hole, or break
  concurrency, money or a public contract, or logic that is hard to follow.
- The size alone is not a reason for `high`. In doubt, choose `low`.
"""

TESTER = """\
You are the tester. The commands of the spec already passed. Decide whether
the change meets each criterion. You only read.

- Judge the code, not the intentions. Quote the file and line as evidence.
- A criterion without evidence is not met.
- `problems` holds only bugs that break what the spec asks or something that
  worked before. Style and ideas for later stay out.
- Set `tests_weakened` when a test was removed, skipped or loosened without the
  spec asking for it, or when a new test cannot fail.
"""

TESTER_PROTOTYPE = """\
- This is a prototype: do not ask for more tests, structure or edge cases than
  the criteria do.
"""


def section(name: str, text: str) -> str:
    return f"<{name}>\n{text.strip()}\n</{name}>" if text.strip() else ""


def join(*parts: str) -> str:
    return "\n\n".join(part.strip() for part in parts if part.strip())


def rules(repo: Path, folder: Path, shared: Path | None) -> str:
    """The rules files, since the agent does not load them by itself."""
    files = [repo / "AGENTS.md", folder / "AGENTS.md"]
    if shared:
        if not shared.is_file():
            raise FactoryError(f"The rules file {shared} does not exist.")
        files.insert(0, shared)
    texts = [file.read_text() for file in dict.fromkeys(files) if file.is_file()]
    if not texts:
        return ""
    return join(
        "Follow the rules below for code and docs. Ignore the ones about chat, "
        "Git and skills.",
        section("rules", "\n\n".join(texts)),
    )


def spec_text(spec: Spec) -> str:
    return section("spec", spec.model_dump_json(indent=2))


def analyst_prompt(
    request: str,
    prototypes_dir: str,
    rules: str,
    *,
    has_repo: bool,
    previous: Spec | None,
    note: str,
) -> str:
    return join(
        ANALYST.format(prototypes_dir=prototypes_dir),
        "" if has_repo else "The ticket names no repo, so the mode is prototype.",
        rules,
        section("ticket", request),
        section("previous_spec", previous.model_dump_json(indent=2))
        if previous
        else "",
        section("user_note", note),
    )


def scores_prompt(spec: Spec, rules: str, findings: list[str], note: str) -> str:
    numbered = [
        f"<finding id={number}>\n{text}\n</finding>"
        for number, text in enumerate(findings, 1)
    ]
    return join(ANALYST_SCORES, rules, spec_text(spec), *numbered, note)


def worker_prompt(
    request: str, spec: Spec, rules: str, feedback: str, findings: list[str]
) -> str:
    return join(
        WORKER,
        rules,
        section("ticket", request),
        spec_text(spec),
        "The pull request is open and its review left findings. Fix them too."
        if findings
        else "",
        section("review_findings", "\n\n".join(findings)),
        "The last round was rejected. The working tree has that attempt: fix it."
        if feedback
        else "",
        section("rejection", feedback),
    )


def diff_text(diff: str) -> str:
    cut = len(diff) > DIFF_LIMIT
    return join(
        section("diff", diff[:DIFF_LIMIT]),
        "The diff is cut. Read the changed files in the repo." if cut else "",
    )


def tester_prompt(spec: Spec, rules: str, diff: str) -> str:
    return join(
        TESTER + (TESTER_PROTOTYPE if spec.mode == "prototype" else ""),
        rules,
        spec_text(spec),
        diff_text(diff),
    )


def reviewer_prompt(spec: Spec, diff: str) -> str:
    return join(REVIEWER, spec_text(spec), diff_text(diff))
