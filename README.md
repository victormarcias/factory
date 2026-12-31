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
3. The worker builds it on a `feature/<ticket>` branch of a clone of the repo,
   running any command inside a sandbox. When something that only the user can
   solve stops it, the run pauses and asks.
4. The checks run, in the clone, the commands of the spec, the ones that GitHub
   will run on the pull request and the commit hook. A failure goes back to the
   worker without calling the reviewer.
5. The reviewer compares the diff with each criterion, and rejects weakened
   tests. It also chooses the effort of the PR Agent review.
6. The change is committed, pushed and opened as a pull request. The factory
   waits for its review, attends each finding and waits for the review of each
   fix, until nothing is left to fix.
7. Ready for Approval: the user checks the pull request and merges it.

Abandoned work goes to a Git stash of the repo.

## Clone

Each run works in its own clone, in `data/clones/`, and never touches the
checkout of the repo: it can have any branch and uncommitted changes. The clone
is made before the spec is written, and every agent reads it.

- It has the same `origin`, author and hooks as the repo. Ignored files are not
  in it: dependencies are installed in the clone, and secrets stay out.
- The branch starts from `origin/develop` in a repo that has it, and from the
  default branch of `origin` in the rest. The pull request goes to that base. A
  branch that the repo or `origin` already has is never reused.
- The factory commits in the clone, brings the branch to the repo and pushes it
  from there. A local branch that is checked out, or has commits of its own,
  stays as it is: the clone pushes, the commit is in `origin/<branch>`, and the
  run warns about it.
- The clone is deleted when the run ends and its work is in the repo. A stopped
  or paused run keeps it.

## Sandbox

Every shell command of the worker runs without asking, inside the sandbox of the
operating system, and no command can leave it. A run does not start without one.

- The commands and the file tools write only in the clone and in temporary
  folders, never in `.git`. The caches of npm, uv and pip are temporary.
- They cannot read `.env` or `.cv-secret` files, `~/.ssh`, `~/.aws`, `~/.gnupg`
  or the GitHub credentials.
- The network reaches only the domains of `allowed_domains` in `config.toml`.
  `config.example.toml` has the package registries of npm and Python.
- The analyst and the reviewer only read.

The agents and the commands of the worker get these variables of the user, and
no other one of the user reaches them:

- `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `TERM` and `TZ`.
- `TMPDIR`, `TMP` and `TEMP`.
- `LANG`, `LANGUAGE`, `LC_ALL`, `LC_COLLATE`, `LC_CTYPE`, `LC_MESSAGES`,
  `LC_MONETARY`, `LC_NUMERIC` and `LC_TIME`.
- `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_OAUTH_TOKEN` and `NODE_EXTRA_CA_CERTS`, for
  the agent CLI.

The worker also gets the variables of its caches.

The sandbox covers the worker only. The checks run the commands of the spec, the
steps of the workflows and the commit hook outside of it, with the permissions
and the environment of the user, and they run the code that the worker wrote.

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

An iteration is one pass of the flow: worker, checks, reviewer and, with a pull
request open, its review. A run has 5 at most, from start to end. Failed checks,
a rejection of the reviewer and review findings to fix or check each start the
next one. A blocked worker that goes on and a retried step stay in the same
iteration.

With something pending and no iteration left, the run ends as `unresolved`,
with the reason. It asks nothing.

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
- A fix passes the checks and the reviewer, and is pushed to the same pull
  request. The run waits for the review of the new commit and attends it like
  the first one.
- The run ends as `delivered` when the last review leaves nothing to fix or
  check.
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

- One run works at a time, and a run that waits for the approval of its spec
  counts as working.
- In the sandbox of macOS, `pip` verifies with its own certificates, through
  `PIP_USE_DEPRECATED=legacy-certs`.

## Development

```bash
./run-tests.sh
./run-agent-tests.sh
```

`run-agent-tests.sh` tests the sandbox with the real agent. It needs the agent
signed in and a sandbox, spends its quota and fails without them. No workflow
runs it.
