"""The instructions of each role."""

from pathlib import Path

from factory.errors import FactoryError
from factory.models import Finding, RepoCommand, Spec

DIFF_LIMIT = 200_000

ANALYST = """\
You are the analyst. Turn the ticket into a spec that a developer can
build and a reviewer can check. Read the repo first. You only read.

- Criteria: few, concrete and verifiable from the code or a test. Cover what
  the ticket asks and nothing else.
- Write the criteria and the questions in the language of the ticket. The
  title and the summary are in English.
- Mode `project` changes the current repo.
- `commands` holds only what this ticket needs of its own, such as a build.
  The factory finds and runs the tests of the repo, and its commit hook runs
  the linter: leave both out. In this mode the list may be empty.
- Mode `prototype` creates something new and small in its own folder. Its path
  is `{prototypes_dir}/<name>`. It needs one or two commands that prove it works.
- Commands run in order from `path`, without a shell: one program each, no
  pipes, no `&&`, no variables. If dependencies must be installed, that is the
  first command. Never deploy, publish or touch anything outside the repo.
- What the ticket leaves open goes in `questions`. Do not guess. Each one has
  its context and two or more options, each with its effect, all in the
  language of the ticket.
"""

REVIEWER_VERDICTS = """\
You are the reviewer. An automatic reviewer left findings on the pull
request that builds the spec. Classify each one. Decide by the spec, the code
and the rules of the user and of the repo. Read the repo first. You only read.

`kind` is one of these. A right finding is fixed however minor it is.

- `correct`: it is right, and its fix fits the spec.
- `changes_spec`: it is right, and its fix changes the approved spec: it goes
  against a criterion, or asks for behavior that no criterion covers.
- `architecture`: it is right, but its fix asks for an architecture decision,
  such as a new dependency.
- `preexisting`: it is right, but the bug was there before the pull request.
- `style`: a style preference that no rule asks for.
- `false`: it is wrong.
- `unconfirmed`: reading cannot tell whether it is right. A test will.

- `reason` says why, and is posted on the pull request when the finding is not
  fixed. Say there what is wrong with the finding or with its suggested fix, or
  why the fix does not belong to this pull request.
- Set `repeats` to the number of an earlier finding when this one is about the
  same problem, even with another text or in another place.
- Answer every finding, with its number as `id`.
"""

SPEC_REVISION = """\
The review of the pull request left findings that the previous spec does not
allow to fix. Update the spec so that its criteria cover their fix. Keep the
rest, with the same mode and path. Ask only what the findings leave open.
"""

WORKER = """\
You are the developer. Build the spec in this repo.

- Do what the criteria ask and nothing else.
- Every criterion that can be tested gets a test.
- Never remove, skip or loosen a test to make it pass.
- When a test fails, fix the cause in the code. Change a test only when the
  spec changes that behavior, or when the test itself is wrong.
- Run the commands of the spec before you finish.
- The working tree may hold an earlier attempt: reuse or replace it.
- When the spec asks to delete files or folders, delete them with `git rm`
  (`-r` for a folder) and go on, without asking or waiting for the user: you
  work on a separate branch and have permission to delete in it. A deletion is
  never a reason to use `blocked`.
- `git rm` is your only Git command to change anything. Leave the changes
  uncommitted.
- When something that only the user can solve stops the work, like a denied
  permission, say in `blocked` what it is and what you need. Finish the rest
  first. A failing test or a hard problem is yours to solve, never a block.
"""

TESTER = """\
You are the tester. Find the tests that exist in `{scope}` and run them. You do
not change any file, and you run nothing but the script below.

- Look for tests in every folder of `{scope}`, and nowhere else: manifests,
  config files, CI workflows and test folders tell how they run.
- Only tests: no linter, build or deploy.
- Run each test command with its own call, in the foreground, like this:
  `{script} <folder> '<command>'`
  `<folder>` is relative to `{scope}`. `<command>` is one quoted argument with
  one program: no pipes, no `&&`, no variables, no `*`.
- The script accepts test and dependency tools, and the scripts of the repo. It
  refuses any other program and code written in the command.
- The script records each result. A command that it already ran is not run
  again: it answers with the first result.
- When the tests cannot start without their dependencies, install them with the
  script first, and leave that command out of `commands`.
- Report in `commands` every test command that you found, with the same folder
  and command that you gave to the script. Without tests, run nothing and leave
  it empty.
"""

WORKER_TESTS = """\
The repo has these tests. The factory runs them after you, and you can run them
too. Each one runs only in its folder: go there first with `cd`, in a call of its
own, and write the command exactly as it is here. Then go back to your folder.
"""

WORKER_BROKEN = """\
The tests of the repo already failed before this change, and the user chose to
have them repaired in the same pull request. Fix them too.
"""

REVIEWER_BROKEN = """\
The tests of the repo already failed before this change, and the user chose to
have them repaired in the same pull request. That repair is part of the change,
even if no criterion covers it.
"""

WORKER_UNCONFIRMED = """\
A finding marked `unconfirmed` could not be checked by reading. For each one,
write a test that reproduces it. If the test fails, fix the code and keep the
test. If it passes, delete the test. Add to `reproductions` one entry for each,
with its number as `id`, whether it was `reproduced` and in `tried` what the
test did.
"""

REVIEWER = """\
You are the reviewer. The tests of the repo and the commands of the spec
already passed. Decide whether the change meets each criterion. You only read.

- Judge the code, not the intentions. Quote the file and line as evidence.
- A criterion without evidence is not met.
- `problems` holds only bugs that break what the spec asks or something that
  worked before. Style and ideas for later stay out.
- Set `tests_weakened` when a test was removed, skipped or loosened, or when a
  new test cannot fail. A changed test is right only when the spec changes that
  behavior, or when the test itself was wrong.
- An automatic reviewer reads the pull request after you. Choose its `effort`:
  `high` for a change that can lose data, open a security hole, or break
  concurrency, money or a public contract, or for logic that is hard to
  follow. `low` for the rest. The size alone is not a reason for `high`.
"""

REVIEWER_PROTOTYPE = """\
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


def revision_note(findings: list[str]) -> str:
    return join(SPEC_REVISION, section("review_findings", "\n\n".join(findings)))


def finding_text(finding: Finding, *, mark: str = "") -> str:
    return f"<finding id={finding.id}{mark}>\n{finding.text}\n</finding>"


def verdicts_prompt(
    spec: Spec,
    rules: str,
    diff: str,
    findings: list[Finding],
    left: list[Finding],
    note: str,
    broken: str = "",
) -> str:
    earlier = [
        f"<earlier_finding number={number} kind={f.kind}>\n{f.text}\n"
        f"Why it was not fixed: {f.tried or f.reason}\n</earlier_finding>"
        for number, f in enumerate(left, 1)
    ]
    return join(
        REVIEWER_VERDICTS,
        rules,
        spec_text(spec),
        broken_text(REVIEWER_BROKEN, broken),
        diff_text(diff),
        "Earlier reviews left these findings without a fix." if earlier else "",
        *earlier,
        *(finding_text(f) for f in findings),
        note,
    )


def tester_prompt(scope: Path, script: str, missing: list[RepoCommand]) -> str:
    listed = "\n".join(f"- `{c.command}` in {c.folder}" for c in missing)
    return join(
        TESTER.format(scope=scope, script=script),
        "You reported these test commands and did not run them. Run each one "
        "with the script, and report them again."
        if missing
        else "",
        section("missing_commands", listed),
    )


def broken_text(instruction: str, log: str) -> str:
    return join(instruction, section("failing_tests", log)) if log else ""


def worker_prompt(
    request: str,
    spec: Spec,
    rules: str,
    feedback: str,
    findings: list[Finding],
    tests: list[RepoCommand],
    repo: Path,
    broken: str,
) -> str:
    listed = "\n".join(f"- `{c.command}` in `{repo / c.folder}`" for c in tests)
    marked = [
        finding_text(f, mark=" unconfirmed" if f.unchecked else "") for f in findings
    ]
    return join(
        WORKER,
        rules,
        section("ticket", request),
        spec_text(spec),
        join(WORKER_TESTS, listed) if tests else "",
        broken_text(WORKER_BROKEN, broken),
        "The pull request is open and its review left findings. Fix them too."
        if findings
        else "",
        WORKER_UNCONFIRMED if any(f.unchecked for f in findings) else "",
        section("review_findings", "\n\n".join(marked)),
        "The last iteration was rejected. The working tree has that attempt: fix it."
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


def reviewer_prompt(spec: Spec, rules: str, diff: str, broken: str = "") -> str:
    return join(
        REVIEWER + (REVIEWER_PROTOTYPE if spec.mode == "prototype" else ""),
        rules,
        spec_text(spec),
        broken_text(REVIEWER_BROKEN, broken),
        diff_text(diff),
    )
