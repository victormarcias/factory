---
name: factory
description: Turn a Linear ticket into a pull request with a PO, a worker and a QA agent that iterate up to 5 rounds, asking the user to approve the spec first. Use when the user runs /factory with a ticket id, or asks the factory to build, resume, retry or abandon a ticket.
model: sonnet
metadata:
  author: Victor Marcias
---

# factory

Run the flow of one ticket. The program does the work; this skill reads the
ticket, asks the user and updates the ticket.

Every command is `uv run --project "$PROJECTS_ROOT/factory" factory …`. It
prints one JSON object. Run `start`, `resume` and `retry` in the background,
because they can take an hour, and wait for the notice that they ended.

Never write code, touch Git or open the pull request yourself, even when a run
fails.

## Start

1. Without a ticket id, ask for it. Without a Linear connector in the session,
   stop and say so.
2. Run `status <ticket>`. If it is `waiting` or `stopped`, continue from there
   in "Answer the result". An error that says it has no run is the normal case.
3. Read the ticket: title, description, comments and labels. The label of the
   `Repo` group is the repo. No label means a new prototype.
4. Write the title, description and comments to
   `$PROJECTS_ROOT/factory/data/<ticket>.md`, as they are.
5. Move the ticket to the team's "in progress" state.
6. Run `start <ticket> --repo <repo> --file <that file>`. Leave `--repo` out
   for a prototype.

## Answer the result

`waiting`, `waiting_for: spec`: show the repo, the mode, the criteria, the
commands and the open questions, in short lines. Then ask with a
multiple-choice question: approve, change something or abandon. Open questions
are asked first, and their answers go in the note of `revise`.

- Approved: comment the spec on the ticket, then `resume <ticket> approve`.
- Change: `resume <ticket> revise --note "<what to change>"`.
- Abandon: `resume <ticket> abandon`.

`waiting`, `waiting_for: review`: the pull request is open. Show each
finding with its score and whether it is about security or its fix changes the
spec, in short lines.
Ask which ones to fix with a multiple-choice question.

- Decide: `resume <ticket> decide --accept <ids> --reject <ids>`. Every
  finding shown goes in one of the two lists.
- Abandon: `resume <ticket> abandon`.

`waiting`, `waiting_for: limit`: say in one or two lines what still fails, and
that the repo stays on the branch of the factory meanwhile. Ask: more rounds,
another spec or abandon. Offer only what `actions` lists: an open pull
request has no other spec.

- More: `resume <ticket> more --rounds <n>`.
- Another spec: `resume <ticket> respec --note "<what to change>"`.
- Abandon: `resume <ticket> abandon`.

`delivered`: comment the pull request link on the ticket and move it to the
team's "in review" state, or leave it in progress if there is none. Give the
user the link, the rounds and the list price.

`abandoned`: with `pr_url`, the pull request stays open: move the ticket to
the team's "in review" state. Without it, move the ticket back to the state it
had. If there is a branch, say that the work is in the repo's Git stash.

`error` or `stopped`: show the message. If the cause is fixed, or the user
fixes it, run `retry <ticket>`, or `start` again when `status` has no run.
Otherwise offer to abandon.

A run keeps its ticket: every stop, decision and pull request is a comment
on it, and no other ticket is opened for them.

Only the user approves a spec, decides on a finding, adds rounds or
abandons. Comments on the ticket
start with 🤖.
