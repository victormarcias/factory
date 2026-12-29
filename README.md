# <img src="favicon.png" alt="" width="32" height="32"> factory

[![Tests][tests-badge]][tests-runs]
[![PR Agent][review-badge]][review-runs]
[![Version][version-badge]][releases]
[![Last commit][commit-badge]][commits]

[tests-badge]: https://github.com/victormarcias/factory/actions/workflows/tests.yml/badge.svg?branch=develop
[tests-runs]: https://github.com/victormarcias/factory/actions/workflows/tests.yml
[review-badge]: https://github.com/victormarcias/factory/actions/workflows/pr_agent.yml/badge.svg?event=pull_request
[review-runs]: https://github.com/victormarcias/factory/actions/workflows/pr_agent.yml
[version-badge]: https://img.shields.io/github/v/release/victormarcias/factory?label=version
[releases]: https://github.com/victormarcias/factory/releases
[commit-badge]: https://img.shields.io/github/last-commit/victormarcias/factory/develop?label=last%20commit
[commits]: https://github.com/victormarcias/factory/commits/develop

[Español](README.es.md)

Turns a ticket into a reviewed pull request with four agents.

![Flow from the ticket to the reviewed pull request](docs/flow.svg)

1. The analyst reads the ticket and the repo, and writes a spec: acceptance
   criteria, mode and the commands of the ticket that check the work.
2. The user answers the open questions of the spec in the chat, asks for
   changes or abandons it. A spec without them is approved on its own.
3. The tester finds the tests of the repo and runs them on the new
   `feature/<ticket>` branch. When they already fail, the run pauses and asks.
4. The worker builds the change on that branch. When something that only the
   user can solve stops it, the run pauses and asks.
5. The checks run the commands of the spec, the tests of the repo, which the
   tester runs again, and the commit hook. A failure goes back to the worker
   without calling the reviewer.
6. The reviewer compares the diff with each criterion, and rejects weakened
   tests. It also chooses the effort of the PR Agent review.
7. The change is committed, pushed and opened as a pull request. The factory
   waits for its review, attends each finding and waits for the review of each
   fix, until nothing is left to fix.
8. Ready for Approval: the user checks the pull request and merges it.

Abandoned work goes to a Git stash.

## Dashboard

From `start` until the run ends, the program serves a page on
`http://localhost:8001`, prints its URL and opens it in the browser. A busy port
stops the run before anything starts.

- The header shows the ticket, with a link to it, the title of the spec and a
  one-sentence summary.
- The stages Spec, Worker, Checks, Reviewer and Ready for Approval filter the
  steps. In the last one, the pull request waits for the user, with links to it
  and to the ticket. Each step has its time. One with detail opens to show it:
  the spec, the files that an iteration touched, why it started and what
  changed in it.
- Next to the status, the header shows the iteration of the run, as in
  `delivered · 2 of 5 iterations`.
- A line marked `Iteration <n>` separates the steps of each iteration from the
  ones before it. With a stage chosen, it shows only between visible steps.
- The page updates itself, and keeps the chosen stage and the open steps.
- The Spec stage shows the ticket, each spec that the analyst wrote and each
  change that the user asked for. The spec is approved in the chat, and the page
  shows that it waits.
- The other pauses are answered with buttons: a blocked worker, which can go on
  with a note from the user, tests that already fail, which can be fixed, and a
  failed step, which can be retried. All of them can be abandoned. Each question
  shows what happened, what changes and what each option does.
- The "PR" link opens the pull request in `linear.review`.
- Confetti falls when the pull request is ready to review.

The server takes answers only from its own page and from the command line.

## Logs

A run that ends as `delivered`, `unresolved` or `abandoned` leaves its log in
`data/<ticket>-factory-log.json`: the state that the page shows, with a version
number. A run that was cut without one gets it when the ticket starts again. A
log that is still there from an earlier run is renamed to
`<ticket>-<number>-factory-log.json`.

`/factory` attaches the log to the ticket when the run ends, as a new
attachment, and deletes the local copy once attached. A log that stays in
`data/` is pending, and the next `/factory <ticket>` uploads it.

## Tests

The tester is the agent that runs the tests of the repo, with the cheapest
model. It edits no file, and its only command is a script of the factory that
records each command, its exit code and its output. The script runs one program
without a shell, with the time limit of `command_timeout_minutes`. It accepts
known test and dependency tools and the scripts of the repo, and refuses any
other program, shell characters and code written in the command. The tools are
listed in `programs.py`. The code decides from that record whether the tests
passed.

- In `project` mode it looks for tests in the whole repo, and in `prototype`
  mode in the folder of the prototype.
- It runs before the worker starts and in every iteration before the reviewer.
- When it reports a test command that the record does not have, it is called
  once more. If the command is still missing, the step fails, and can be retried
  or abandoned. This spends no iteration.
- A command of the spec that is also a test of the repo, in the same folder,
  runs once in each check.
- A repo without tests gets the commands of the spec and the commit hook.

Tests that already fail before the worker pause the run, with their log:

- `fix`: the worker repairs them in the same pull request.
- `abandon`: the run ends as `abandoned`.

The worker fixes the cause of a failure. It changes a test only when the spec
changes that behavior or the test is wrong, and the reviewer rejects a weakened
test.

## Iteration limit

An iteration is one pass of the flow: worker, checks, reviewer and, with a pull
request open, its review. A run has 5 at most, from start to end. Failed checks,
a rejection of the reviewer and review findings to fix or check each start the
next one. A blocked worker that goes on and a retried step stay in the same
iteration.

With something pending and no iteration left, the run ends as `unresolved`,
with the reason. It asks nothing, and the repo returns to the base branch.

- Without a pull request, the work is committed, pushed and opened as a draft
  that says what is missing. Work that the commit hook rejects, or that has
  files that may hold secrets, goes to a Git stash. So does a run with no
  change.
- With a pull request, the unfinished fix goes to a Git stash, and the pull
  request stays as it was.
- With review findings to fix or check, each one is answered on the pull request
  as left unfixed or unchecked.

## Review

In a repo where a workflow of `.github/workflows/` uses `pr-agent`, the run
waits up to 15 minutes for the review of the pull request. A review that fails
or does not arrive stops the run, and `retry` waits again.

The effort that the reviewer chose, `low` or `high`, goes in the description of
the pull request as `Review effort: <effort>`. The workflow passes it to PR
Agent in `config.reasoning_effort`, as
[pr_agent.yml](.github/workflows/pr_agent.yml) does. Without that line, the
effort is `low`. [Review models](docs/review-models.md) compares the models that
can write the review.

The reviewer classifies each finding of the review and says why, by the spec,
the code and the rules of the user and of the repo:

| Finding                        | What happens                     |
| ------------------------------ | -------------------------------- |
| Right                          | The worker fixes it              |
| Right, but changes the spec    | Goes back to the analyst         |
| Right, but asks a new decision | Goes to a new ticket             |
| Right, but older than the PR   | Goes to a new ticket             |
| Style that no rule asks for    | Discarded                        |
| False                          | Discarded                        |
| Cannot be told by reading      | The worker tries to reproduce it |

A new decision is one of architecture. To reproduce a finding, the worker
writes a test, and fixes it if the test fails.

- A finding that changes the spec starts an iteration at the analyst, who
  updates the spec for the same pull request. The run pauses for the user only
  when the new spec has open questions or new commands.
- A test that reproduces a finding stays with its fix. One that passes is
  deleted. When no finding is reproduced and nothing else has to be fixed, the
  run ends without a new commit.
- A fix passes the checks and the reviewer, and is pushed to the same pull
  request. The run waits for the review of the new commit and attends it like
  the first one.
- The run ends as `delivered` when the last review leaves nothing to fix or
  check.
- A finding for a ticket is a `new_ticket` fact, and the run goes on. `/factory`
  creates the ticket, related to the one of the run.
- From the second review on, a finding that repeats one left without a fix gets
  the same answer.
- Abandoning leaves the pull request open and stashes the unfinished fix.

Each finding is answered in its own thread. One without a thread, from the main
review, is answered in a new comment that quotes it.

| Finding            | Answer                          | Thread   |
| ------------------ | ------------------------------- | -------- |
| Fixed              | The commit that fixes it        | Resolved |
| Discarded          | Why                             | Open     |
| For a ticket       | Why it is not fixed here        | Open     |
| Not reproduced     | What was tried                  | Open     |
| No iterations left | That it is unfixed or unchecked | Open     |

## Modes

| Mode        | Where                               | Checks                                    |
| ----------- | ----------------------------------- | ----------------------------------------- |
| `project`   | The repo of the ticket              | Tests of the repo, commands of the ticket |
| `prototype` | A new folder in the prototypes repo | Tests of the folder, one or two commands  |

## Setup

It needs [uv](https://docs.astral.sh/uv/), the
[GitHub CLI](https://cli.github.com/) and the coding agent CLI, both signed in.

```bash
# Folder that holds the repos.
export PROJECTS_ROOT="<folder>"
cp config.example.toml config.toml
uv sync
mkdir -p ~/.claude/skills
ln -s "$PWD/.claude/skills/factory" ~/.claude/skills/factory
```

## Use

`/factory <ticket>` in the coding agent runs everything, in a session with the
tracker's connector. The command line does the same without the tracker:

```bash
uv run factory start DEV-12 --repo my-app --file ticket.md
uv run factory status DEV-12
```

`start` serves the dashboard and keeps running until the run ends. When the spec
is written, `status` shows it and `resume` answers it from another terminal:

```bash
uv run factory resume DEV-12 revise --note "Leave the API out"
uv run factory resume DEV-12 approve
```

Each `resume` sends its answer to `start` and ends. The later pauses are
answered on the dashboard. For a run whose process is no longer alive, `resume`
and `retry` answer it, serve the dashboard again and keep running until it ends:

```bash
uv run factory resume DEV-12 continue --note "Leave that file out"
uv run factory resume DEV-12 fix
uv run factory resume DEV-12 abandon
uv run factory retry DEV-12
```

`log` opens the dashboard of a past run in the browser, to read it. It takes the
run from the local history, or from a log file with `--file`, and leaves the
page in `data/`. `/factory log <ticket>` does it with the log in the ticket:

```bash
uv run factory log DEV-12
uv run factory log DEV-12 --file DEV-12-factory-log.json
```

`stdout` has one JSON line for each fact of the run, as it happens: spec
written, spec approved, stop, decision, pull request, new ticket and the reason
of each rejected iteration. The last line is the result. The progress goes to
`stderr`.

`list_price_usd` is what the agent calls would cost at the API list price.

## Limits

- The repo must have no uncommitted changes, and stays on the branch of the
  factory until the run ends. One run works at a time, and a run that waits for
  the approval of its spec counts as working.
- The branch starts from the remote copy of the checked-out branch, which has
  to be `develop` in a repo that has one. The pull request goes to it.
- The agents edit only inside the repo. The worker can run the commands of the
  spec and the test commands that the tester ran before it started. It can
  delete tracked files and folders with `git rm`, and the agents have no other
  Git command that changes anything.
- The commands of the spec and the tests run the code that the worker wrote,
  with the permissions of the user. The tester chooses the commands that it
  gives to the script, and they run without asking the user. The script limits
  the programs, but a script of the repo can do anything that the user can.

## Development

```bash
./run-tests.sh
```
