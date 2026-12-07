"""The factory's state for one PR, kept in one PR comment that the factory edits.

No new store: the PR already exists, people can read the state, and only the factory App writes it.
"""

import json
from dataclasses import asdict, dataclass, field, fields

MARK = "<!-- factory-state -->"


@dataclass
class PrState:
    ticket: str
    rounds: dict = field(default_factory=lambda: {"review": 0, "ci": 0, "conflict": 0})
    handled_reviews: list = field(default_factory=list)
    handled_check_sha: str = ""
    handled_conflict_sha: str = ""
    runs: list = field(default_factory=list)
    handed_over: bool = False

    def add_run(self, mode: str, cost: float, build: str, at: str) -> None:
        self.runs.append({"mode": mode, "cost": round(cost, 4), "build": build, "at": at})

    @property
    def total_cost(self) -> float:
        return round(sum(r["cost"] for r in self.runs), 4)

    def runs_on(self, day: str) -> int:
        return sum(1 for r in self.runs if r["at"].startswith(day))

    def cost_on(self, day: str) -> float:
        return round(sum(r["cost"] for r in self.runs if r["at"].startswith(day)), 4)


def render_state(state: PrState) -> str:
    body = json.dumps(asdict(state), indent=2)
    return f"{MARK}\n**Factory state** (the factory edits this comment)\n\n```json\n{body}\n```\n"


def parse_state(comment: str) -> PrState | None:
    if not comment.startswith(MARK):
        return None
    raw = comment.split("```json", 1)[1].rsplit("```", 1)[0]
    known = {f.name for f in fields(PrState)}
    # An older factory wrote fields that are gone now (e.g. preview_sha); keep what this version knows.
    return PrState(**{k: v for k, v in json.loads(raw).items() if k in known})
