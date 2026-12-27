# factory

Turns a ticket into a pull request with three agents.

![Flow from the ticket to the reviewed pull request](docs/flow.svg)

1. The PO reads the ticket and the repo, and writes a spec: acceptance
   criteria, mode and the commands that check the work.
2. The user approves the spec, asks for changes or abandons it.
3. The worker builds it on a `feature/<ticket>` branch.
4. The checks run the commands of the spec and the commit hook. A failure goes
   back to the worker without calling QA.
5. QA compares the diff with each criterion, and rejects weakened tests.
6. An approved change is committed, pushed and opened as a pull request.

After 5 rejected rounds the run stops and asks: more rounds, a new spec or
abandon. Abandoned work goes to a Git stash.

## Review

In a repo where a workflow of `.github/workflows/` uses `pr-agent`, the run
waits up to 10 minutes for the review of each pushed commit. A review that fails
or does not arrive stops the run, and `retry` waits again.

The PO scores each finding of the review from 1 to 10. A security finding goes
to the user at any score:

| Finding                  | What happens                |
| ------------------------ | --------------------------- |
| About security           | The user accepts or rejects |
| 7 or more                | The worker fixes it         |
| 5 or 6                   | The user accepts or rejects |
| Less than 5              | Noted on the pull request   |
| Its fix changes the spec | The user accepts or rejects |

- A rejected finding is noted on the pull request. An accepted spec change is
  added to the criteria.
- A fix passes the checks and QA, and is pushed to the same pull request. Its
  rounds count from zero, and running out of them offers more rounds or abandon.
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
uv run factory resume DEV-12 approve
uv run factory resume DEV-12 revise --note "Leave the API out"
uv run factory resume DEV-12 more --rounds 2
uv run factory resume DEV-12 respec --note "Use the old format"
uv run factory resume DEV-12 decide --accept 1 3 --reject 2
uv run factory resume DEV-12 abandon
uv run factory retry DEV-12
uv run factory status DEV-12
```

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
