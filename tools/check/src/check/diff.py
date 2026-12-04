"""Read a git diff into simple records: which file changed, which lines were added and removed."""

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


@dataclass
class FileChange:
    path: str
    added: dict[int, str] = field(default_factory=dict)  # new line number -> text
    removed: list[str] = field(default_factory=list)

    @property
    def size(self) -> int:
        return len(self.added) + len(self.removed)


def read_diff(root: Path | str, base: str, head: str) -> list[FileChange]:
    """Return the changes between the merge base of base..head and head."""
    out = subprocess.run(
        ["git", "diff", "--no-color", "--unified=0", "--no-renames", f"{base}...{head}"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return parse_diff(out)


def parse_diff(text: str) -> list[FileChange]:
    changes: list[FileChange] = []
    current: FileChange | None = None
    line_no = 0
    for line in text.splitlines():
        if line.startswith("diff --git "):
            # "diff --git a/x b/x": the b/ side is the path after the change.
            path = line.split(" b/", 1)[1]
            current = FileChange(path=path)
            changes.append(current)
        elif current is None or line.startswith(("--- ", "+++ ", "index ", "new file", "deleted file")):
            continue
        elif m := HUNK.match(line):
            line_no = int(m.group(1))
        elif line.startswith("+"):
            current.added[line_no] = line[1:]
            line_no += 1
        elif line.startswith("-"):
            current.removed.append(line[1:])
    return changes
