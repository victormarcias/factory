#!/bin/sh
# Linter, type checker and tests: the same checks for a person and a push.
set -e
cd "$(dirname "$0")"
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
