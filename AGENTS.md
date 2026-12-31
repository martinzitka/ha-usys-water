# Instructions for coding agents

`.venv` belongs to Windows. In WSL or Linux, plain `uv run` or `uv sync` replaces it.
Set this first, in every shell call that uses uv:

    export UV_PROJECT_ENVIRONMENT="$HOME/.cache/usys-water-dev"

- Lint and unit tests: `uv run --locked ruff check`, `uv run --locked pytest`
- Tests inside Home Assistant: `tools/test_ha.sh` (has its own environment)
