#!/bin/sh
# Tests with the real agent. They need it signed in and a sandbox, and they spend
# its quota, so no workflow runs them.
set -e
cd "$(dirname "$0")"
uv run pytest agent_tests --numprocesses=0 "$@"
