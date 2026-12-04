"""sample-check: the simplified stand-in for `latica check`.

sample-check rules  --base origin/main [--unit apps/notes-api] [--coverage coverage.json]
sample-check policy --base origin/main [--authors a,b]
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from check.diff import read_diff
from check.policy import Change, risk_class
from check.rules import run_rules


def _authors(root: str, base: str, head: str) -> list[str]:
    out = subprocess.run(
        ["git", "log", "--format=%an", f"{base}..{head}"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return sorted({a for a in out.splitlines() if a})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sample-check")
    parser.add_argument("command", choices=["rules", "policy"])
    parser.add_argument("--root", default=".")
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--unit")
    parser.add_argument("--coverage", type=Path)
    parser.add_argument("--authors", help="Comma-separated; default: the commit authors in git")
    parser.add_argument("--escalations", default="", help="Comma-separated rule IDs from reviewers")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    args = parser.parse_args(argv)

    result = run_rules(
        read_diff(args.root, args.base, args.head), unit=args.unit, coverage_file=args.coverage
    )
    if args.command == "rules":
        if args.format == "json":
            print(json.dumps(result.as_dict(), indent=2))
        elif not result.findings:
            print("sample-check: no findings")
        else:
            for f in result.findings:
                print(f"{f.rule} {f.severity} {f.path}: {f.message}")
        return 1 if result.blocked else 0

    facts = dict(result.facts)
    facts["escalations"] = [e for e in args.escalations.split(",") if e]
    authors = args.authors.split(",") if args.authors else _authors(args.root, args.base, args.head)
    decision = risk_class(Change(paths=facts["paths"], authors=authors, facts=facts))
    if args.format == "json":
        print(json.dumps({**decision.as_dict(), "authors": authors, "facts": facts}, indent=2))
    else:
        print(f"{decision.name} auto_merge={decision.auto_merge}")
        for r in decision.reasons:
            print(f"  - {r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
