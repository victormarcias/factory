# factory

`/factory DEV-12` turns a Linear ticket into a pull request: a PO agent writes
a spec, the user approves it, and a worker and a QA agent iterate up to 5
rounds. With PR Agent in the repo, it also resolves the review of the pull
request. A UI change waits for the user to approve its screenshot. The user
answers every pause on the page of the run.

It reads the ticket, comments on it and moves its state through the Linear
connector. In the repo of the ticket it creates a `feature/*` branch, pushes it
and opens the pull request. Instructions: [SKILL.md](SKILL.md).
