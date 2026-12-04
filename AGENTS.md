# Agent notes for factory-sample

- This repo is a sample monorepo for the software factory prototype. The code is fake.
- Units: `apps/notes-api` (FastAPI app with a small page), `libs/common`. `tools/` holds the factory and its rules.
- Run the tests: `uv run --all-packages pytest`. Lint: `uv run ruff check .` and `uv run ruff format .`.
- Agents never change `.github/`, `tools/`, any `AGENTS.md` or the root `pyproject.toml` (rule FAC-001).
