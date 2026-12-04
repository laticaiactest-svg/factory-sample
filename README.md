# factory-sample

A tiny monorepo with a minimum software factory: a Linear ticket goes in, a tested pull request comes out,
and the risk policy decides whether a person must approve it. It is the prototype of *The Latica Software
Factory — Requirements and Design* (v1.2). The code in `apps/` is fake on purpose.

## What runs where

| Component | Where it lives | Where it runs | Who starts it |
|---|---|---|---|
| Job `factory/factory-poll` | `LynxMD/latica` → `infra/jenkins/jobs/dev/factory/` | Dev Jenkins, label `factory-ctl` | Jenkins cron, every 2 minutes |
| Job `factory/factory-run` | `LynxMD/latica` → `infra/jenkins/jobs/dev/factory/` | Dev Jenkins, label `factory` (1 VM per run) | `factory-poll` |
| Orchestrator code (`factory poll`, `factory run`) | `tools/factory/src/factory` (this repo) | On the Jenkins VM, outside the container | The two jobs |
| The agent container (Claude Code) | `tools/factory/agent/` (this repo) | `docker run` on the same VM | `factory run` |
| Rules and risk policy (`sample-check`) | `tools/check` (this repo) | The gate on the VM, and CI | `factory run`, CI |
| CI (`tests`, `factory-rules`) | `.github/workflows/ci.yml` | GitHub-hosted runners | Every PR and push to main |
| Policy approver | `.github/workflows/policy.yml` | GitHub-hosted runners, file from `main` only | After CI |
| Preview (simplified) | `tools/factory/preview.sh` | Docker on the factory VM: the app plus Playwright | `factory-run`, when the UI changed |

## One ticket, step by step

1. A person adds the label `factory` to a ticket in the Linear team FSB.
2. `factory-poll` finds it within 2 minutes, checks the definition of ready, sets `factory-running`, and starts
   one `factory-run` build.
3. `factory-run` clones this repo, starts the agent container, and gives it the ticket on stdin.
4. The agent writes tests first, then code. It returns a JSON result. The container holds no GitHub or Linear key.
5. The gate checks the diff (FAC rules) and runs the tests again, outside the container.
6. `factory-run` pushes the branch `factory/<ticket>-<slug>` and opens the PR with the risk class.
7. CI runs. The policy approver approves R0 and plain R1 PRs (in `enforce` mode); a person approves the rest.
8. Each poll mirrors the PR to Linear, and starts a rework run on "Request changes", a red check or a conflict.

## Labels in Linear

`factory` (a person asks) → `factory-running` → `factory-review` → `factory-merged`.
Also: `factory-needs-info`, `factory-declined`, `factory-failed`, `factory-rework`, `factory-approved`, `factory-stop`.

## Run the tests

```bash
uv sync --all-packages
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

## Limits (tools/factory/src/factory/config.py)

| Limit | Value |
|---|---|
| Runs at the same time | 2 (the Jenkins pool size) |
| Open PRs that wait for a person (WIP) | 5 |
| Rework rounds per PR | review 3, CI 2, conflict 2 |
| Cost per run / per ticket / per day | $15 / $40 / $150 and 20 runs |
