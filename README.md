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
| Preview | `tools/factory/preview/`, `factory preview` | One k3s VM per PR in the dev platform VPC (see `tools/factory/preview/README.md`) | `factory-poll` starts `factory-preview` on each new head; it removes the VM when the PR closes, and after 7 days |

## One ticket, step by step

1. A person adds the label `factory` to a ticket in the Linear team FLAB (key FLA).
2. `factory-poll` finds it within 2 minutes, checks the definition of ready, sets `factory-running`, and starts
   one `factory-run` build.
3. `factory-run` clones this repo, starts the agent container, and gives it the ticket on stdin.
4. The agent writes tests first, then code. It returns a JSON result. The container holds no GitHub or Linear key.
5. The gate checks the diff (FAC rules) and runs the tests again, outside the container.
6. `factory-run` pushes the branch `factory/<ticket>-<slug>` and opens the PR with the risk class.
7. CI runs. The policy approver approves `routine` PRs and `standard` PRs with no UI change (in `enforce` mode); a person approves the rest.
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

## Building blocks, risk points and how far the prototype proves them (2026-12-03)

| # | Block | Risk point | Proved so far | Proved by the live scenarios |
|---|---|---|---|---|
| 1 | Trigger (poll Linear) | Label lock races, Linear key, polling cost | `plan()` unit tests: ready/needs-info/declined, WIP, slots, daily cap, stop | 1, 6 |
| 2 | Run on a Jenkins VM | Docker on agents, own pool, no `latica` executor taken | Jenkins tests + smoke test (templates load, Jenkinsfiles lint) | 1 |
| 3 | Agent (`claude -p` in Docker) | Headless login, `dontAsk` deny rules, JSON result, cost | Image builds; CLI accepts every flag; unauthenticated run gives a clean `failed` | 1, 7, 8 |
| 4 | Gate (rules + tests outside the agent) | Guarded paths, weakened tests, scope, coverage, secrets | 25 rule/policy tests; run tests refuse `.github/` edits and red tests | 4 |
| 5 | Keys | Token leaks to agent code | Clone without a token, push with a one-time header; the gate's tests run in a keyless container (test) | 7 |
| 6 | GitHub write and CI | App permissions, required checks | CI green on main; branch protection (2 checks, 1 approval, stale approvals dismissed) | 1 |
| 7 | Policy approver | `routine` merge with no human; never for a person's PR | Policy tests; workflow from `main` via `workflow_run`; observe mode on | 5 |
| 8 | Preview | VPN-only URLs, UI evidence | One VM per PR on AWS (factory-preview #1, #2): app, fence check, UI tests, screenshot | 1 (UI ticket) |
| 9 | Feedback loops | Request changes, red CI, conflict, handover, loops on own comments | `plan()` and `run()` tests: rework, round limits, writers only, merge commit, handover | 2, 3 |
| 10 | Limits and audit | Runaway cost, no trail | `--max-budget-usd`, ticket and day caps, watchdog for `factory-stop`, `Factory-Run` trailer | 8 |

Open risks the prototype does not cover yet: network egress allowlist for the agent container (today only
Claude Code deny rules); the decision model in the ready check (structural check only); LLM reviewers;
whether an App approval counts as a code owner review (D2: code owner review is off here).
