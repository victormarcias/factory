# factory

`/factory DEV-12` turns a Linear ticket into a pull request. When the run ends,
its log is written to the `data/` folder of the factory, attached to the ticket
without asking, and deleted from the folder. A log that is still there is
pending, and the next `/factory <ticket>` uploads it. In a run, an analyst agent
writes a spec, the user answers its open questions in the chat, and a worker
and a reviewer agent work in up to 5 iterations. A quick local Pre-Review looks
for serious problems before each push. The Code Review on GitHub has 2 rounds at
most by default, and the second one only verifies the fixes. Its effort is low,
or high with the label `Review effort: high` on the ticket. The reviewer
classifies its findings and the right ones are fixed. Each finding is answered
in its thread, and the threads of the fixed ones are resolved. A finding that
asks for an architecture decision, or a bug older than the pull request, goes to
a new ticket. The user checks the pull request and merges it. The page of the
run is open from the start, and the other pauses are answered there.
`/factory log DEV-12` opens the page of a past run, from the log attached to the
ticket.

It reads the ticket, comments on it, moves its state and creates the new tickets
through the Linear connector. In the repo of the ticket it creates a `feature/*`
branch, pushes it and opens the pull request. Instructions:
[SKILL.md](SKILL.md).
