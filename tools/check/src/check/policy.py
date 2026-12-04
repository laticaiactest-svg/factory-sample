"""The risk policy: a fixed function from the change to a class R0..R3.

The class can only go up: each fact may raise it, nothing lowers it. The policy approver workflow and
the orchestrator both call this function, so they always agree.
"""

from dataclasses import dataclass, field
from fnmatch import fnmatch

BOTS = {"dependabot[bot]", "renovate[bot]"}
FACTORY = {"factory-sample-bot[bot]"}  # the factory App; its PRs may auto-merge at R1
R3_PATHS = [".github/*", "tools/*", "infra/*", "CODEOWNERS", "renovate.json"]
R2_PATHS = ["*/auth/*", "*/migrations/*"]
LOCK_PATHS = ["uv.lock", "*/uv.lock", "pyproject.toml", "*/pyproject.toml"]
DOC_PATHS = ["*.md"]
NOT_DOCS = ["AGENTS.md", "*/AGENTS.md"]
ORDER = ["R0", "R1", "R2", "R3"]


@dataclass
class Change:
    paths: list[str]
    authors: list[str]
    facts: dict = field(default_factory=dict)


@dataclass
class Decision:
    name: str
    auto_merge: bool
    reasons: list[str]

    def as_dict(self) -> dict:
        return {"class": self.name, "auto_merge": self.auto_merge, "reasons": self.reasons}


def _any(paths: list[str], patterns: list[str]) -> list[str]:
    return [p for p in paths if any(fnmatch(p, pat) for pat in patterns)]


def risk_class(change: Change) -> Decision:
    reasons: list[str] = []
    level = "R1"
    paths = change.paths
    facts = change.facts

    bot_only = bool(change.authors) and set(change.authors) <= BOTS
    lock_only = bool(paths) and len(_any(paths, LOCK_PATHS)) == len(paths)
    docs_only = bool(paths) and len(_any(paths, DOC_PATHS)) == len(paths) and not _any(paths, NOT_DOCS)
    if bot_only and lock_only:
        level = "R0"
        reasons.append("A bot wrote every commit, and only lock or version lines changed.")
    elif docs_only:
        level = "R0"
        reasons.append("Only documentation changed.")
    else:
        reasons.append("A code change.")

    def raise_to(new: str, why: str) -> None:
        nonlocal level
        reasons.append(why)
        if ORDER.index(new) > ORDER.index(level):
            level = new

    if deps := facts.get("new_dependencies"):
        raise_to("R2", f"New dependency: {', '.join(deps)}.")
    if hit := _any(paths, R2_PATHS):
        raise_to("R2", f"Sensitive path: {', '.join(hit)}.")
    if esc := facts.get("escalations"):
        raise_to("R2", f"A reviewer escalated: {', '.join(esc)}.")
    if hit := _any(paths, R3_PATHS):
        raise_to("R3", f"CI, tools or infra changed: {', '.join(hit)}.")

    ui = bool(facts.get("ui_changed"))
    if ui:
        reasons.append("The UI changed, so a person looks at the preview.")
    auto_merge = level == "R0" or (level == "R1" and not ui)
    if not set(change.authors) <= BOTS | FACTORY:
        # A person's PR goes through normal human review; the policy never approves for people.
        auto_merge = False
        reasons.append("A person wrote a commit, so a person reviews it.")
    return Decision(level, auto_merge, reasons)
