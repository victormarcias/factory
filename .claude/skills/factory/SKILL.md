---
name: factory
description: Turn a Linear ticket into a reviewed pull request with an analyst, a worker, a tester and a reviewer agent, in up to 5 rounds, while the user approves the spec in the chat, answers the pauses on the run's page and merges the pull request. Use when the user runs /factory with a ticket id, or asks the factory to build, resume, retry or abandon a ticket.
model: sonnet
metadata:
  author: Victor Marcias
---

# factory

Run the flow of one ticket. The program does the work; this skill reads the
ticket, starts the run, settles the spec with the user in the chat and records
on the ticket what happens. From the approval on, the user answers on the page
that the program serves.

Every command is `uv run --project "$PROJECTS_ROOT/factory" factory …`. Run
`start`, `resume` and `retry` in the background. `start` and `revise` end when
the spec is written. `approve` stays alive, also while it waits for the user,
until the run ends.

Never write code, touch Git, open the pull request or decide a pause for the
user, even when a run fails.

## Start

1. Without a ticket id, ask for it. Without a Linear connector in the session,
   stop and say so.
2. Run `status <ticket>`. A run that is `waiting` for its spec goes to "The
   spec"; another `waiting` or `stopped` run goes to "A run without a
   process". An error that says it has no run is the normal case.
3. Read the ticket: title, description, comments and labels. The label of the
   `Repo` group is the repo. No label means a new prototype.
4. Write the title, description and comments to
   `$PROJECTS_ROOT/factory/data/<ticket>.md`, as they are.
5. Move the ticket to the team's "in progress" state.
6. Run `start <ticket> --repo <repo> --file <that file>`. Leave `--repo` out
   for a prototype.
7. The last line is the result. A `waiting` run goes to "The spec".

## The spec

1. Show the spec of the result in the chat: summary, criteria, mode, path and
   commands.
2. Ask its open questions as multiple-choice questions, with their options.
3. Discuss it with the user. Keep the changes, and call the analyst only when
   the user has no more of them.
4. With changes, run `revise --note "<every change>"` once, with each question
   next to its answer, and show the new spec.
5. Without changes, ask with a multiple-choice question: `approve` or
   `abandon`. Only the user approves.

Both are `resume <ticket> <action>`. After `approve`, give the user the URL of
the page, printed after `Dashboard:`.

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

After the approval, the user answers every pause on the page: a blocked worker
and a failed step. When a `stopped` fact arrives, show its reason in the chat
with the URL of the page. The factory decides on the findings of the review.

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
page again. Run `retry <ticket>` for a `stopped` run. For one that is `waiting`
for the worker, show the `reason` that `status` returns and ask with a
multiple-choice question, offering only what `actions` lists:
`resume <ticket> continue --note "<answer>"`, or `abandon`.

A run keeps its ticket: no other ticket is opened for its stops, decisions or
pull request. Only the user approves a spec, answers a blocked worker or
abandons.
Comments on the ticket start with 🤖.
