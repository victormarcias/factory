---
name: factory
description: Turn a Linear ticket into a reviewed pull request with an analyst, a tester, a worker and a reviewer agent, in up to 5 iterations, while the user answers the open questions of the spec in the chat, answers the pauses on the run's page and merges the pull request. Use when the user runs /factory with a ticket id, asks the factory to build, resume, retry or abandon a ticket, or runs /factory log <ticket> to see a past run.
model: sonnet
metadata:
  author: Victor Marcias
---

# factory

Run the flow of one ticket. The program does the work; this skill reads the
ticket, starts the run, settles the spec with the user in the chat and records
on the ticket what happens. The program serves a page from the start of the run
to its end. The user settles the spec in the chat and answers the other pauses
on the page.

Every command is `uv run --project "$PROJECTS_ROOT/factory" factory …`. Run
`start`, `resume` and `retry` in the background. `start` stays alive, also while
it waits for the user, until the run ends. `resume` hands its answer to that
process and ends with the status `sent`. Without that process, `resume` and
`retry` take its place and stay alive until the run ends.

Never write code, touch Git, open the pull request or decide a pause for the
user, even when a run fails.

`log <ticket>` goes to "The log of a run". Any other argument is a ticket to
start.

## Start

1. Without a ticket id, ask for it. Without a Linear connector in the session,
   stop and say so.
2. Upload every pending log, as "Saving the log" says.
3. Run `status <ticket>`. A run that is `waiting` for its spec goes to "The
   spec"; another `waiting` or `stopped` run goes to "A run without a
   process". An error that says it has no run is the normal case.
4. Read the ticket: title, description, comments and labels. The label of the
   `Repo` group is the repo. No label means a new prototype.
5. Write the title, description and comments to
   `$PROJECTS_ROOT/factory/data/<ticket>.md`, as they are.
6. Move the ticket to the team's "in progress" state.
7. Run `start <ticket> --repo <repo> --file <that file>`. Leave `--repo` out
   for a prototype.
8. Give the user the URL of the page, printed after `Dashboard:`, as soon as it
   appears.
9. Follow the output of the process. The `spec_written` fact goes to "The spec".

## The spec

1. Show the spec of the `spec_written` fact, or of `status`, in the chat:
   summary, criteria, mode, path and commands.
2. Ask its open questions as multiple-choice questions, with their options.
3. Discuss it with the user. Keep the changes, and call the analyst only when
   the user has no more of them.
4. With changes, run `revise --note "<every change>"` once, with each question
   next to its answer. The new spec arrives in another `spec_written` fact.
5. Without open questions or changes, run `approve` without asking.

Both are `resume <ticket> <action>`. The page stays on the same URL.

## While it runs

Keep following the output of the process. Each JSON line with one of these facts
is one comment on the ticket, in short lines:

| `fact`          | Comment                                          |
| --------------- | ------------------------------------------------ |
| `spec_approved` | The approved spec                                |
| `rejected`      | The iteration and why it was rejected            |
| `stopped`       | What stopped the run and why                     |
| `decision`      | What the user decided                            |
| `pull_request`  | The link, on `linear.review`, and if it is draft |

The user answers these pauses on the page: a blocked worker, tests that already
fail and a failed step, also when the analyst or the tester fails. When a
`stopped` fact arrives, show its reason in the chat with the URL of the page.

## Tests

The tester finds the tests of the repo and runs them before the worker starts
and in every iteration before the reviewer. When they already fail before the
worker, the run waits: `fix` has the worker repair them in the same pull
request, and `abandon` ends the run. The worker can run the commands of the
spec, the test commands that the tester ran before it started and `git rm`.

## Reviews

The factory attends the review of the pull request, and the one of each fix it
pushes, until nothing is left to fix or the iterations run out. It classifies
the findings, answers them in their threads and resolves the fixed ones. One
that changes the spec sends it back to the analyst: with a new `spec_written`
fact, follow "The spec" again.

Each `new_ticket` fact is a finding that the pull request does not fix. Create
its ticket right away, without asking, while the run goes on:

- No parent, and related to the ticket of the run.
- A title that names the problem.
- A description with the `finding`, its `kind`, the `reason` and the `pr_url`,
  starting with 🤖.

## The result

The last line of the process that serves the page is a JSON object with a
`status`. With `delivered`, `unresolved` or `abandoned`, the run ended: upload
its log as "Saving the log" says.

- `delivered`: move the ticket to the team's "in review" state, or leave it in
  progress if there is none. Give the user the link, the iterations and the
  list price.
- `unresolved`: the iterations ran out. Show `reason` in one or two lines. With
  `pr_url`, move the ticket to "in review"; without it, move it back to the
  state it had and say that the work is in the repo's Git stash.
- `abandoned`: the same ticket states as `unresolved`.
- `error`: show the message. If the cause is fixed, or the user fixes it, run
  `retry <ticket>`, or `start` again when `status` has no run.

## A run without a process

`resume` and `retry` answer a run only when its process is gone, and serve the
page again. Run `retry <ticket>` for a `stopped` run. For one that is `waiting`
for the worker or for the tests, show the `reason` that `status` returns and ask
with a multiple-choice question, offering only what `actions` lists:
`resume <ticket> continue --note "<answer>"`, `resume <ticket> fix`, or
`abandon`.

A run keeps its ticket: no other ticket is opened for its stops, decisions or
pull request. Only a `new_ticket` fact opens one. Only the user answers the
questions of a spec, a blocked worker or failing tests, and only the user
abandons.
Comments on the ticket start with 🤖.

## Saving the log

The program writes the log of a run that ends to
`$PROJECTS_ROOT/factory/data/<ticket>-factory-log.json`. Every file in that
folder whose name ends in `factory-log.json` is a pending log. A ticket with
more than one has the others as `<ticket>-<number>-factory-log.json`.

Upload the log as soon as its run ends, with any of its three statuses. Upload
all the pending ones on every `/factory <ticket>`, before starting or resuming
the run. Do it without asking and without waiting for the merge.

1. With the Linear connector, attach the file to the ticket that starts its
   name, as a new attachment titled `<ticket>-factory-log.json`. Never replace
   an earlier attachment, and never put the content of the log in the
   description or in a comment.
2. Read the attachments of the ticket. Delete the local file only after
   confirming that it is attached there. A log that could not be uploaded stays
   in the folder: say so and go on.

## The log of a run

`/factory log <ticket>` opens the page of a past run in the browser. It starts
nothing and changes nothing on the ticket.

1. Read the attachments of the ticket. The logs are the ones whose title ends in
   `factory-log.json`, one for each run. With more than one, ask which with a
   multiple-choice question, by date.
2. Download it right away, because its URL expires, to
   `$PROJECTS_ROOT/factory/data/<ticket>-past-run.json`:
   `curl -fsSL -o <that file> "<url>"`.
3. Run `log <ticket> --file <that file>`. When the ticket has no log, run
   `log <ticket>`, which reads the local history.
4. Say that the page is open. When there is no local run either, say that the
   ticket has no log.
