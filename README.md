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

Turns a ticket into a reviewed pull request with three agents.

![Flow from the ticket to the reviewed pull request](docs/flow.svg)

1. The analyst reads the ticket and the repo, and writes a spec: acceptance
   criteria, mode and the commands that check the work.
2. The user answers the open questions of the spec in the chat, asks for
   changes or abandons it. A spec without them is approved on its own.
3. The worker builds it on a `feature/<ticket>` branch. When something that only
   the user can solve stops it, the run pauses and asks.
4. The checks run the commands of the spec, the ones that GitHub will run on the
   pull request and the commit hook. A failure goes back to the worker without
   calling the reviewer.
5. Pre-Review: the reviewer takes a quick look at the diff, for serious problems
   only. One goes back to the worker.
6. The change is committed, pushed and opened as a pull request.
7. Code Review: the factory waits for the review of the pull request, attends
   each finding and pushes the fix, for 2 rounds at most. The second round only
   verifies.
8. Approval: the user checks the pull request and merges it.

Abandoned work goes to a Git stash.

## Checks of GitHub

The factory runs the `run` steps of the workflows that start on `pull_request`,
in order and each in its folder, before it opens the pull request. It reads the
workflows from the base branch, so the change cannot edit its own checks. The
tools that they use have to be installed.

It leaves out what only GitHub can run: the `uses` steps, and the ones with a
condition, variables, another shell or a `${{ }}` expression. It also leaves out
the steps with `continue-on-error` and the workflows that filter their pull
requests.

## Dashboard

From `start` until the run ends, the program serves a page on
`http://localhost:8001`, prints its URL and opens it in the browser. A busy port
stops the run before anything starts.

- The header shows the ticket, with a link to it, the title of the spec and a
  one-sentence summary.
- The stages Spec, Build, Checks, Pre-Review, Code Review and Approval filter
  the steps. Pre-Review is marked `local`, and Code Review `GitHub`. In the last
  one, the pull request waits for the user, with links to it and to the ticket.
- When the run goes back to an earlier stage, an arrow under the boxes goes from
  the stage that failed to the stage where the run resumed. There is one for
  each route, and it stays until the run ends. While the run is in the stage
  that it just went back to, a light travels along that arrow.
- Each step has its time and how long it took since the step before, in seconds
  or minutes. The first step and the decisions of the user have no duration.
- A step opens to show its description: the spec, the files that an iteration
  touched, why it started, what changed in it or what happened. Text between
  backticks shows as code, except in the changes of an iteration and in a
  refused answer.
- Each review of Code Review says its round, as in `Review 1 of 2`. Its steps,
  and those of Pre-Review, show what the review checks.
- Next to the status, the header shows the iteration of the run, as in
  `delivered · 2 of 5 iterations`.
- A line marked `Iteration <n>` separates the steps of each iteration from the
  ones before it. With a stage chosen, it shows only between visible steps.
- The page updates itself, and keeps the chosen stage and the open steps.
- The Spec stage shows the ticket, each spec that the analyst wrote and each
  change that the user asked for. The spec is approved in the chat, and the page
  shows that it waits.
- The other pauses are answered with buttons: a blocked worker, which can go on
  with a note from the user, and a failed step, which can be retried. Both can
  be abandoned. Each question shows what happened, what changes and what each
  option does.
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

## Iteration limit

An iteration is one pass of the flow: worker, checks, Pre-Review and, with a
pull request open, Code Review. A run has 5 at most, from start to end. Failed
checks, a rejection of the Pre-Review and review findings to fix or check each
start the next one. A blocked worker that goes on and a retried step stay in the
same iteration.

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

## Pre-Review

Before the pull request opens, and before each fix is pushed, the reviewer looks
at the diff with low effort. A serious problem is a criterion of the spec that
is not met, a weakened test or a bug that breaks something. With any, the change
goes back to the worker; with none, it goes on.

## Code Review

In a repo where a workflow of `.github/workflows/` uses `pr-agent`, the run
waits up to 15 minutes for the review of the pull request. A review that fails
or does not arrive stops the run, and `retry` waits again.

A round is a review, its fix, the checks, the Pre-Review and the push. A run
attends `max_review_rounds` rounds at most, 2 by default. The first review looks
at the whole change. On each push,
[the workflow](.github/workflows/pr_agent.yml) asks PR Agent to say whether the
earlier findings were fixed, and to report as new only the bugs that the fix
introduced.

The effort of the review is `low`. To ask for `high`, add the label
`Review effort: high` to the ticket before `/factory`, or pass
`--review-effort high` to `start`. The description of the pull request then has
the line `Review effort: high`, which the workflow passes to PR Agent in
`config.reasoning_effort`. [Review models](docs/review-models.md) compares the
models that can write the review.

The reviewer classifies each finding of the review and says why, by the spec,
the code and the rules of the user and of the repo.

In the first review, every right finding is fixed. From the second one on, only
bugs, security problems and criteria of the spec that are not met are fixed.
Any other right finding is minor.

| Finding                        | What happens                     |
| ------------------------------ | -------------------------------- |
| Right                          | The worker fixes it              |
| Right, but minor               | It is not fixed                  |
| Right, but changes the spec    | Goes back to the analyst         |
| Right, but asks a new decision | Goes to a new ticket             |
| Right, but older than the PR   | Goes to a new ticket             |
| Style that no rule asks for    | Discarded                        |
| False                          | Discarded                        |
| Cannot be told by reading      | The worker tries to reproduce it |

A new decision is one of architecture. To reproduce a finding, the worker
writes a test, and fixes it if the test fails.

- From the second review on, a finding goes back to the analyst, to a new ticket
  or to be reproduced only when it is a bug, a security problem or an unmet
  criterion. A minor one that asks for a new decision or is older than the PR is
  minor. A minor finding takes no iteration and opens no ticket.
- A finding that changes the spec starts an iteration at the analyst, who
  updates the spec for the same pull request. The run pauses for the user only
  when the new spec has open questions or new commands.
- A test that reproduces a finding stays with its fix. One that passes is
  deleted. When no finding is reproduced and nothing else has to be fixed, the
  run ends without a new commit.
- A fix passes the checks and the Pre-Review, and is pushed to the same pull
  request. While there are rounds left, the run waits for the review of the new
  commit.
- The run ends as `delivered` when a review leaves nothing to fix or check, or
  once the fix of the last round is pushed and its findings are answered. It
  does not wait for another review.
- A finding for a ticket is a `new_ticket` fact, and the run goes on. `/factory`
  creates the ticket, related to the one of the run.
- From the second review on, a finding that repeats one left without a fix gets
  the same answer.
- Findings of one review about the same problem are attended once: the worker
  gets it once, at most one ticket is asked for, and each finding gets the same
  answer.
- Abandoning leaves the pull request open and stashes the unfinished fix.

Each finding is answered in its own thread. One without a thread, from the main
review, is answered in a new comment that quotes it.

| Finding            | Answer                          | Thread   |
| ------------------ | ------------------------------- | -------- |
| Fixed              | The commit that fixes it        | Resolved |
| Discarded          | Why                             | Open     |
| Minor              | That it is right, and why not   | Open     |
| For a ticket       | Why it is not fixed here        | Open     |
| Not reproduced     | What was tried                  | Open     |
| No iterations left | That it is unfixed or unchecked | Open     |

## Modes

| Mode        | Where                               | Checks                      |
| ----------- | ----------------------------------- | --------------------------- |
| `project`   | The repo of the ticket              | Its tests, linter and build |
| `prototype` | A new folder in the prototypes repo | One or two commands         |

## Setup

It needs [uv](https://docs.astral.sh/uv/), the
[GitHub CLI](https://cli.github.com/) and the coding agent CLI, both signed in.
The sandbox is built into macOS; Linux needs `bubblewrap` and `socat`.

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
- The worker runs any command without asking, inside the sandbox of the
  operating system. It writes only in the repo and in a temporary folder, never
  in `.git`. It cannot read `.env` files, keys or GitHub credentials, and
  connects only to the `allowed_domains` of `config.toml`.
- The worker changes `.claude/skills/` of the repo only when a criterion of the
  approved spec names that path. The permission covers the whole folder, only
  with the Edit and Write tools: the commands of the sandbox cannot write there.
- The checks run outside the sandbox: the code that the worker wrote gets the
  permissions of the user.

## Development

```bash
./run-tests.sh
# Tests the sandbox with the real agent, and spends its quota.
./run-agent-tests.sh
```
