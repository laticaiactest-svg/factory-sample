"""The risk policy: a fixed function from the change to a risk class:
routine (no human), standard (a human only for UI or an escalation), sensitive (the unit owner approves),
out-of-scope (the factory declines; a person does it).

The class can only go up: each fact may raise it, nothing lowers it. The policy approver workflow and
the orchestrator both call this function, so they always agree.
"""

from dataclasses import dataclass, field
from fnmatch import fnmatch

BOTS = {"dependabot[bot]", "renovate[bot]"}
FACTORY = {"factory-sample-bot[bot]"}  # the factory App; its PRs may auto-merge when standard
OUT_OF_SCOPE_PATHS = [".github/*", "tools/*", "infra/*", "CODEOWNERS", "renovate.json"]
SENSITIVE_PATHS = ["*/auth/*", "*/migrations/*"]
LOCK_PATHS = ["uv.lock", "*/uv.lock", "pyproject.toml", "*/pyproject.toml"]
DOC_PATHS = ["*.md"]
NOT_DOCS = ["AGENTS.md", "*/AGENTS.md"]
ROUTINE, STANDARD, SENSITIVE, OUT_OF_SCOPE = "routine", "standard", "sensitive", "out-of-scope"
ORDER = [ROUTINE, STANDARD, SENSITIVE, OUT_OF_SCOPE]  # only ever raised, never lowered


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
    level = STANDARD
    paths = change.paths
    facts = change.facts

    bot_only = bool(change.authors) and set(change.authors) <= BOTS
    lock_only = bool(paths) and len(_any(paths, LOCK_PATHS)) == len(paths)
    docs_only = bool(paths) and len(_any(paths, DOC_PATHS)) == len(paths) and not _any(paths, NOT_DOCS)
    if bot_only and lock_only:
        level = ROUTINE
        reasons.append("A bot wrote every commit, and only lock or version lines changed.")
    elif docs_only:
        level = ROUTINE
        reasons.append("Only documentation changed.")
    else:
        reasons.append("A code change.")

    def raise_to(new: str, why: str) -> None:
        nonlocal level
        reasons.append(why)
        if ORDER.index(new) > ORDER.index(level):
            level = new

    if deps := facts.get("new_dependencies"):
        raise_to(SENSITIVE, f"New dependency: {', '.join(deps)}.")
    if hit := _any(paths, SENSITIVE_PATHS):
        raise_to(SENSITIVE, f"Sensitive path: {', '.join(hit)}.")
    if esc := facts.get("escalations"):
        raise_to(SENSITIVE, f"A reviewer escalated: {', '.join(esc)}.")
    if hit := _any(paths, OUT_OF_SCOPE_PATHS):
        raise_to(OUT_OF_SCOPE, f"CI, tools or infra changed: {', '.join(hit)}.")

    ui = bool(facts.get("ui_changed"))
    if ui:
        reasons.append("The UI changed, so a person looks at the preview.")
    auto_merge = level == ROUTINE or (level == STANDARD and not ui)
    if not set(change.authors) <= BOTS | FACTORY:
        # A person's PR goes through normal human review; the policy never approves for people.
        auto_merge = False
        reasons.append("A person wrote a commit, so a person reviews it.")
    return Decision(level, auto_merge, reasons)
