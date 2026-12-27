# factory

Turns a ticket into a pull request with three agents.

![Flow from the ticket to the reviewed pull request](docs/flow.svg)

1. The analyst reads the ticket and the repo, and writes a spec: acceptance
   criteria, mode and the commands that check the work.
2. The user approves the spec in the chat, asks for changes or abandons it.
3. The worker builds it on a `feature/<ticket>` branch.
4. The checks run the commands of the spec and the commit hook. A failure goes
   back to the worker without calling the tester.
5. The tester compares the diff with each criterion, and rejects weakened tests.
6. An approved change is committed, pushed and opened as a pull request.

Abandoned work goes to a Git stash.

## Dashboard

From the approval of the spec until the run ends, the program serves a page on
`http://127.0.0.1:8001` and prints its URL. It does not open the browser. A
busy port stops the approval before anything starts.

- The stages Spec, Worker, Checks, Tester and PR filter the steps. Each step
  has its time and opens to show its detail: the spec, the files that a round
  touched, why the round started and what changed in it.
- The page updates itself, and keeps the chosen stage and the open steps.
- The later pauses are answered with buttons: the findings of the review and a
  failed step, which can be retried or abandoned. Each question shows what
  happened, what changes and what each option does.
- The "PR" link opens the pull request in `linear.review`.
- Confetti falls when the pull request is ready to review.

The server takes answers only from its own page.

## Round limit

After 5 rejected rounds the run ends as `unresolved`, with the reason of the
last rejection. It asks nothing, and the repo returns to the base branch.

- Without a pull request, the work is committed, pushed and opened as a draft
  that says what is missing. Work that the commit hook rejects, or that has
  files that may hold secrets, goes to a Git stash. So does a run with no
  change.
- With a pull request, the unfinished fix goes to a Git stash, and the pull
  request stays as it was.

## Review

In a repo where a workflow of `.github/workflows/` uses `pr-agent`, the run
waits up to 10 minutes for the review of each pushed commit. A review that fails
or does not arrive stops the run, and `retry` waits again.

The analyst scores each finding of the review from 1 to 10. A security finding
goes to the user at any score:

| Finding                  | What happens                |
| ------------------------ | --------------------------- |
| About security           | The user accepts or rejects |
| 7 or more                | The worker fixes it         |
| 5 or 6                   | The user accepts or rejects |
| Less than 5              | Noted on the pull request   |
| Its fix changes the spec | The user accepts or rejects |

- A rejected finding is noted on the pull request. An accepted spec change is
  added to the criteria.
- A fix passes the checks and the tester, and is pushed to the same pull
  request. Its rounds count from zero.
- A pull request gets 2 fixes at most. The findings of the next review are noted
  on it as pending.
- Abandoning leaves the pull request open and stashes the unfinished fix.

## Modes

| Mode        | Where                               | Checks                      |
| ----------- | ----------------------------------- | --------------------------- |
| `project`   | The repo of the ticket              | Its tests, linter and build |
| `prototype` | A new folder in the prototypes repo | One or two commands         |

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

`start` writes the spec and ends. `status` shows it, and `resume` answers it:

```bash
uv run factory resume DEV-12 revise --note "Leave the API out"
uv run factory resume DEV-12 approve
```

`approve` keeps running until the run ends, and the run is answered on the
dashboard. For a run whose process is no longer alive, these commands answer it
and serve the dashboard again:

```bash
uv run factory resume DEV-12 decide --accept 1 3 --reject 2
uv run factory resume DEV-12 abandon
uv run factory retry DEV-12
```

`stdout` has one JSON line for each fact of the run, as it happens: spec
approved, stop, decision, pull request and the reason of each rejected round.
The last line is the result. The progress goes to `stderr`.

`list_price_usd` is what the agent calls would cost at the API list price.

## Limits

- The repo must have no uncommitted changes, and stays on the branch of the
  factory until the run ends. One run works at a time.
- The branch starts from the remote copy of the checked-out branch, which has
  to be `develop` in a repo that has one. The pull request goes to it.
- The agents edit only inside the repo and cannot use Git. The commands of the
  spec run the code that the worker wrote, with the permissions of the user.

## Development

```bash
./run-tests.sh
```
