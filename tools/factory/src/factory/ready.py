"""The definition of ready: a structural check of the ticket template (the decision model comes later)."""

import re
from dataclasses import dataclass, field

REQUIRED = ["Outcome", "Unit", "Acceptance criteria"]
OUT_OF_SCOPE_UNITS = ("tools/", ".github", "infra/")
GWT = re.compile(r"\bgiven\b.*\bwhen\b.*\bthen\b", re.IGNORECASE | re.DOTALL)


@dataclass
class Ready:
    ok: bool
    unit: str | None = None
    missing: list[str] = field(default_factory=list)
    declined: bool = False


def _sections(text: str) -> dict[str, str]:
    parts = re.split(r"^#{1,4}\s*(.+?)\s*$", text, flags=re.MULTILINE)
    return {parts[i].strip().lower(): parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}


def check_ready(description: str, units: list[str] | None = None) -> Ready:
    sections = _sections(description or "")
    missing = [name for name in REQUIRED if not sections.get(name.lower())]
    unit = sections.get("unit", "").splitlines()[0].strip().strip("`") if sections.get("unit") else None

    criteria = sections.get("acceptance criteria", "")
    items = [line for line in criteria.splitlines() if line.strip().startswith(("-", "*"))] or (
        [criteria] if criteria else []
    )
    if criteria and not all(GWT.search(i) for i in items):
        missing.append("Every acceptance criterion as Given / When / Then")

    if unit and unit.startswith(OUT_OF_SCOPE_UNITS):
        return Ready(
            ok=False,
            unit=unit,
            missing=[f"The unit {unit} is out of scope (risk class out-of-scope): a person does this work."],
            declined=True,
        )
    if unit and units is not None and unit not in units:
        missing.append(f"A known unit (got {unit}; known: {', '.join(units)})")
    return Ready(ok=not missing, unit=unit, missing=missing)
