# factory

`/factory DEV-12` turns a Linear ticket into a pull request. When the run ends,
its log is written to the `data/` folder of the factory, attached to the ticket
without asking, and deleted from the folder. A log that is still there is
pending, and the next `/factory <ticket>` uploads it. In a run, an analyst agent
writes a spec, the user answers its open questions in the chat, and a worker
and a reviewer agent work in up to 5 iterations. With PR Agent in the repo, the
reviewer also chooses the effort of its review and scores the findings, and
the worker fixes them. The user checks the pull request and merges it. The page
of the run is open from the start, and the other pauses are answered there.
`/factory log DEV-12` opens the page of a past run, from the log attached to
the ticket.

It reads the ticket, comments on it and moves its state through the Linear
connector. In the repo of the ticket it creates a `feature/*` branch, pushes it
and opens the pull request. Instructions: [SKILL.md](SKILL.md).
