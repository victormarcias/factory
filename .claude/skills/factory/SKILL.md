---
name: factory
description: Turn a Linear ticket into a pull request with a PO, a worker and a QA agent that iterate up to 5 rounds, while the user approves the spec and decides on the run's page. Use when the user runs /factory with a ticket id, or asks the factory to build, resume, retry or abandon a ticket.
model: sonnet
metadata:
  author: Victor Marcias
---

# factory

Run the flow of one ticket. The program does the work and serves a page where
the user answers it; this skill reads the ticket, starts the run and records on
the ticket what happens.

Every command is `uv run --project "$PROJECTS_ROOT/factory" factory …`. Run
`start`, `resume` and `retry` in the background: the process stays alive, also
while it waits for the user, until the run ends.

Never write code, touch Git, open the pull request or answer a pause yourself,
even when a run fails.

## Start

1. Without a ticket id, ask for it. Without a Linear connector in the session,
   stop and say so.
2. Run `status <ticket>`. If it is `waiting` or `stopped`, go to "A run without
   a process". An error that says it has no run is the normal case.
3. Read the ticket: title, description, comments and labels. The label of the
   `Repo` group is the repo. No label means a new prototype.
4. Write the title, description and comments to
   `$PROJECTS_ROOT/factory/data/<ticket>.md`, as they are. Download the images
   of the ticket to `$PROJECTS_ROOT/factory/data/`.
5. Move the ticket to the team's "in progress" state.
6. Run `start <ticket> --repo <repo> --file <that file>`, with one
   `--image <file>` for each image. Leave `--repo` out for a prototype.
7. Give the user the URL of the page, printed after `Dashboard:`.

## While it runs

Follow the output of the process. Each JSON line with a `fact` is one comment on
the ticket, in short lines:

| `fact`          | Comment                                          |
| --------------- | ------------------------------------------------ |
| `spec_approved` | The approved spec                                |
| `rejected`      | The round and why it was rejected                |
| `stopped`       | What stopped the run and why                     |
| `decision`      | What the user decided                            |
| `pull_request`  | The link, on `linear.review`, and if it is draft |

The user answers every pause on the page: the spec, the screenshot of a UI
change, the findings of the review and a failed step.

## The result

The last line is a JSON object with a `status`.

- `delivered`: move the ticket to the team's "in review" state, or leave it in
  progress if there is none. Give the user the link, the rounds and the list
  price.
- `unresolved`: the rounds ran out. Show `reason` in one or two lines. With
  `pr_url`, move the ticket to "in review"; without it, move it back to the
  state it had and say that the work is in the repo's Git stash.
- `abandoned`: the same ticket states as `unresolved`.
- `error`: show the message. If the cause is fixed, or the user fixes it, run
  `retry <ticket>`, or `start` again when `status` has no run.

## A run without a process

`resume` and `retry` answer a run only when its process is gone, and serve the
page again. Run `retry <ticket>` for a `stopped` run. For a `waiting` one, show
what `status` returns and ask with a multiple-choice question, offering only
what `actions` lists:

- Spec: `resume <ticket> approve`, `revise --note "<change>"` or `abandon`.
- Screenshot: tell the user where the images are and ask, then
  `resume <ticket> approve`, `revise --note "<change>"` or `abandon`.
- Review: `resume <ticket> decide --accept <ids> --reject <ids>`, with every
  finding in one of the two lists, or `abandon`.

A run keeps its ticket: no other ticket is opened for its stops, decisions or
pull request. Only the user approves a spec or a screenshot, decides on a
finding or abandons. Comments on the ticket start with 🤖.
