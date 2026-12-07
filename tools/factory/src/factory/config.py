"""Limits and names. The orchestrator enforces them; the agent cannot change them (tools/ is guarded)."""

LINEAR_TEAM = "FLA"
REPO = "laticaiactest-svg/factory-sample"
BRANCH_PREFIX = "factory/"
FACTORY_BOTS = {"factory-sample-bot[bot]"}  # the factory App's commit and comment identity

POOL_SIZE = 2  # VMs in the Jenkins pool `factory`
WIP_LIMIT = 5  # open PRs waiting for a human (the rope)
ROUND_LIMITS = {"review": 3, "ci": 2, "conflict": 2}
RUN_BUDGET_USD = 15.0
TICKET_BUDGET_USD = 40.0
DAY_RUNS = 20
DAY_BUDGET_USD = 150.0
STUCK_MINUTES = 90  # a run's Jenkins timeout is 60; after 90 silent minutes no run holds the ticket
UNITS = ["apps/notes-api", "libs/common"]
PREVIEW_JOB = "factory/factory-preview"  # one preview VM per factory PR (LynxMD/latica, jobs/dev/factory)

LABELS = {
    "factory",
    "factory-running",
    "factory-needs-info",
    "factory-declined",
    "factory-failed",
    "factory-review",
    "factory-rework",
    "factory-approved",
    "factory-merged",
    "factory-stop",
}
