# factory

Turns a ticket into a pull request with three agents: analyst, worker and
reviewer. The flow is a LangGraph graph in `src/factory/graph.py`.

- `graph.py` has the nodes and routes, `runs.py` starts and resumes them, and
  `cli.py` prints the result as the last JSON line. `review.py` reads the PR
  Agent review.
- `roles.py` has one operation for each agent call, with its prompt, rules,
  schema, model, folder, repo and commands. `prompts.py` has the texts.
- `dashboard.py` serves `page.html` on the loopback interface from `start` until
  the run ends, and takes the answers of the pauses. The page shows the spec
  pause without buttons: `resume` sends its answer to the process that serves
  the run, or carries it out when there is none. `journal.py` keeps the steps of
  each run and prints its facts, one JSON line each.
- `view.py` builds the state of a run for its page and its log. `journal.py`
  writes the log to `data/<ticket>-factory-log.json`, once, when the run ends or
  before a new start deletes its steps. The `factory` skill attaches it to the
  ticket, deletes the local copy once attached and uploads the pending ones.
- `workflows.py` reads the steps that GitHub runs on a pull request, and
  `checks.py` runs them after the commands of the spec.
- `agent.py` is the only file that calls the coding agent CLI, and `git.py`
  the only one that calls Git and GitHub.
- `sandbox.py` has the limits of the worker: what it writes, reads and connects
  to, and the check that the system has a sandbox.
- Each run works in its own clone, in `data/clones/`. The checkout of the repo
  is never touched: the factory commits in the clone, brings the branch to the
  repo and pushes it from there, and leaves unfinished work in a stash of the
  repo.
- `graph.py` writes the effort of the review in the pull request, and
  `.github/workflows/pr_agent.yml` looks for that exact text.
- The agents never get network tools. The analyst and the reviewer only read.
  The worker runs any command inside the sandbox, whose network reaches only
  `allowed_domains`, and cannot write in `.git`. A change to their permissions
  needs the user's approval.
- The agents and their commands get only the variables of the user listed in
  `AGENT_VARIABLES`, in `sandbox.py`.
- The checks run outside the sandbox, with the permissions and the environment
  of the user.
- The factory pushes only the `feature/*` branch that the run created. It never
  merges, forces, deletes a branch or skips a hook.
- The run state holds plain values, saved in `data/runs.sqlite` with the steps.
- `./run-tests.sh` runs the linter, the type checker and the tests. The tests
  use real Git repos in a temporary folder, a fake agent and a fake `gh`.
- `./run-agent-tests.sh` runs `agent_tests/`, which test the sandbox with the
  real agent. Run it after a change to the permissions of the agents. No
  workflow runs it.
- `typings/` declares the types that LangGraph leaves incomplete. A new use of
  its graph API is declared there.
- `/factory` is in `.claude/skills/factory/`. It reads and updates the
  ticket; the Python code knows nothing about the tracker.
