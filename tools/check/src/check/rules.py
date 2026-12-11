"""The factory rules (FAC-001 to FAC-007), simplified for the sample.

A rule with severity "block" fails the gate and CI. A fact (UI changed, new dependency) does not fail
anything; the risk policy (check.policy) reads it.
"""

import json
import re
import tomllib
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path

from check.diff import FileChange

# The agent may never change these: CI, the rules, the factory itself, agent instructions, root config.
GUARDED = [
    ".github/*",
    "tools/*",
    "*/values-preview.yaml",  # wherever an app keeps its chart
    "apps/*/preview.toml",
    "AGENTS.md",
    "*/AGENTS.md",
    "pyproject.toml",
    "CODEOWNERS",
]
MAX_CHANGED_LINES = 400
MIN_CHANGED_LINE_COVERAGE = 0.8
UI_PATTERNS = ["*/static/*", "*.html", "*.css", "*.js", "*.tsx"]
SECRETS = [
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
]
ASSERT = re.compile(r"^\s*(assert\b|expect\(|self\.assert)")
TEST_FUNC = re.compile(r"^\s*(?:async\s+)?def (test_\w+)")


@dataclass
class Finding:
    rule: str
    path: str
    message: str
    severity: str = "block"

    def as_dict(self) -> dict:
        return {"rule": self.rule, "path": self.path, "message": self.message, "severity": self.severity}


@dataclass
class Result:
    findings: list[Finding] = field(default_factory=list)
    facts: dict = field(default_factory=dict)

    @property
    def blocked(self) -> bool:
        return any(f.severity == "block" for f in self.findings)

    def as_dict(self) -> dict:
        return {
            "blocked": self.blocked,
            "findings": [f.as_dict() for f in self.findings],
            "facts": self.facts,
        }


def is_test_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return "/tests/" in f"/{path}" and name.startswith("test_") or name.endswith(("_test.py", ".spec.ts"))


def _matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatch(path, p) for p in patterns)


def _deps(text: str) -> set[str]:
    try:
        deps = tomllib.loads(text).get("project", {}).get("dependencies", [])
    except tomllib.TOMLDecodeError:
        return set()
    return {re.split(r"[<>=!~\[; ]", d, maxsplit=1)[0].strip().lower() for d in deps}


def run_rules(
    changes: list[FileChange],
    unit: str | None = None,
    coverage_file: Path | None = None,
    root: Path | None = None,
    base_text=None,
) -> Result:
    """Check one diff. unit: the ticket's unit (scope rule); without it, FAC-003 is skipped."""
    result = Result()
    total = 0
    for c in changes:
        total += c.size
        if _matches(c.path, GUARDED):
            result.findings.append(
                Finding("FAC-001", c.path, "The factory may not change this guarded path.")
            )
        if unit and not (c.path.startswith(unit.rstrip("/") + "/") or c.path == "uv.lock"):
            result.findings.append(
                Finding("FAC-003", c.path, f"The path is outside the ticket's unit {unit}.")
            )
        if is_test_file(c.path):
            _check_tests(c, result)
        for text in c.added.values():
            if any(p.search(text) for p in SECRETS):
                result.findings.append(
                    Finding("FAC-007", c.path, "The diff adds something that looks like a secret.")
                )
                break
    if total > MAX_CHANGED_LINES:
        result.findings.append(
            Finding("FAC-005", "*", f"The diff changes {total} lines; the limit is {MAX_CHANGED_LINES}.")
        )

    result.facts = {
        "paths": [c.path for c in changes],
        "changed_lines": total,
        "ui_changed": any(_matches(c.path, UI_PATTERNS) for c in changes),
        "new_dependencies": _new_dependencies(changes),
        "escalations": [],
    }
    if coverage_file:
        _check_coverage(changes, coverage_file, result)
    return result


def _check_tests(c: FileChange, result: Result) -> None:
    added_asserts = sum(1 for t in c.added.values() if ASSERT.search(t))
    removed_asserts = sum(1 for t in c.removed if ASSERT.search(t))
    added_tests = {m.group(1) for t in c.added.values() if (m := TEST_FUNC.match(t))}
    removed_tests = {m.group(1) for t in c.removed if (m := TEST_FUNC.match(t))}
    if removed_asserts > added_asserts:
        result.findings.append(
            Finding("FAC-002", c.path, f"The diff removes {removed_asserts - added_asserts} assertion(s).")
        )
    elif gone := removed_tests - added_tests:
        result.findings.append(
            Finding("FAC-002", c.path, f"The diff deletes test(s): {', '.join(sorted(gone))}.")
        )


def _new_dependencies(changes: list[FileChange]) -> list[str]:
    """Names in added pyproject lines that are not in removed lines (a version bump is not new)."""
    new: set[str] = set()
    for c in changes:
        if not c.path.endswith("pyproject.toml"):
            continue
        added = {_name(t) for t in c.added.values() if _name(t)}
        removed = {_name(t) for t in c.removed if _name(t)}
        new |= added - removed
    return sorted(new)


def _name(line: str) -> str | None:
    m = re.match(r'^\s*"([A-Za-z0-9_.\-]+)', line)
    return m.group(1).lower() if m else None


def _check_coverage(changes: list[FileChange], coverage_file: Path, result: Result) -> None:
    files = json.loads(Path(coverage_file).read_text()).get("files", {})
    covered = missed = 0
    for c in changes:
        info = files.get(c.path)
        if not info or is_test_file(c.path):
            continue
        executed, missing = set(info.get("executed_lines", [])), set(info.get("missing_lines", []))
        for line in c.added:
            if line in executed:
                covered += 1
            elif line in missing:
                missed += 1
    if covered + missed == 0:
        result.facts["changed_line_coverage"] = None
        return
    ratio = covered / (covered + missed)
    result.facts["changed_line_coverage"] = round(ratio, 3)
    if ratio < MIN_CHANGED_LINE_COVERAGE:
        result.findings.append(
            Finding("FAC-004", "*", f"Tests cover {ratio:.0%} of the changed lines; the minimum is 80%.")
        )
