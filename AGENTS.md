# factory

Turns a ticket into a pull request with four agents: analyst, tester, worker
and reviewer. The flow is a LangGraph graph in `src/factory/graph.py`.

- `graph.py` has the nodes and routes, `runs.py` starts and resumes them, and
  `cli.py` prints the result as the last JSON line. `review.py` reads the PR
  Agent review.
- `roles.py` has one operation for each agent call, with its prompt, rules,
  schema, model, folder, repo and commands. `prompts.py` has the texts.
- `tester.py` calls the tester until each test that it found has run.
  `record.py` is the script that runs them and keeps their results, which the
  code reads to decide. `programs.py` lists the programs that it accepts. The
  tester runs before the worker starts and in every check.
- `dashboard.py` serves `page.html` on the loopback interface from `start` until
  the run ends, and takes the answers of the pauses. The page shows the spec
  pause without buttons: `resume` sends its answer to the process that serves
  the run, or carries it out when there is none. `journal.py` keeps the steps of
  each run and prints its facts, one JSON line each.
- `view.py` builds the state of a run for its page and its log. `journal.py`
  writes the log to `data/<ticket>-factory-log.json`, once, when the run ends or
  before a new start deletes its steps. The `factory` skill attaches it to the
  ticket, deletes the local copy once attached and uploads the pending ones.
- `agent.py` is the only file that calls the coding agent CLI, and `git.py`
  the only one that calls Git and GitHub, apart from the `git rm` of the worker.
- `graph.py` writes the effort of the review in the pull request, and
  `.github/workflows/pr_agent.yml` looks for that exact text.
- The agents never get network tools. The worker runs the commands of the spec,
  the test commands that ran before it started and `git rm`, the only Git
  command of an agent that changes something. The tester runs `record.py` and no
  other command. A change to their permissions needs the user's approval.
- The factory pushes only the `feature/*` branch that the run created. It never
  merges, forces, deletes a branch or skips a hook.
- The run state holds plain values, saved in `data/runs.sqlite` with the steps.
- `./run-tests.sh` runs the linter, the type checker and the tests. The tests
  use real Git repos in a temporary folder, a fake agent and a fake `gh`.
- `typings/` declares the types that LangGraph leaves incomplete. A new use of
  its graph API is declared there.
- `/factory` is in `.claude/skills/factory/`. It reads and updates the
  ticket; the Python code knows nothing about the tracker.
