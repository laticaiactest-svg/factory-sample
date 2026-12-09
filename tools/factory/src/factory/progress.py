"""One "Factory progress" comment per run on the Linear ticket, edited as the run advances.

The run's stages are written at once; the agent's own checklist at most once a minute. The checklist comes
from /progress/checklist.md, a file the agent keeps (headless Claude Code has no TodoWrite tool), or from
TodoWrite events where the tool exists. Only checklist lines reach Linear: tool calls and tool results can
hold file contents or secrets, so they are never copied.
"""

import json
import re
import threading
import time
from collections.abc import Callable

CHECK = re.compile(r"^\s*[-*] \[([ xX])\] (.+)$")
STAGES = [
    ("started", "Run started"),
    ("agent", "Agent: plan and code"),
    ("checks", "Checks outside the agent: rules and tests"),
    ("pushed", "Branch pushed, PR opened"),
]
MAX_ITEMS = 20  # with MAX_ITEM, the comment stays under MAX_BODY, so no stage is ever cut off
MAX_ITEM = 140
MAX_BODY = 4000


class Progress:
    def __init__(
        self,
        linear,
        issue_id: str,
        run_label: str,
        build_url: str,
        mode: str,
        clock: Callable[[], float] = time.monotonic,
        min_interval: float = 60.0,
    ):
        self.linear, self.issue_id = linear, issue_id
        self.run_label, self.build_url, self.mode = run_label, build_url, mode
        self.clock, self.min_interval = clock, min_interval
        self.states: dict[str, tuple[str, str]] = {}
        self.todos: list[dict] = []
        self.comment_id: str | None = None
        self.last_write: float | None = None
        self.pending = False

    def stage(self, key: str, state: str, note: str = "") -> None:
        """state: running | done | failed. A stage change is written at once."""
        self.states[key] = (state, note)
        self._write()

    def on_event(self, line: str) -> None:
        """One line of `claude --output-format stream-json`."""
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            return
        if event.get("type") != "assistant":
            return
        for block in (event.get("message") or {}).get("content") or []:
            if block.get("type") == "tool_use" and block.get("name") == "TodoWrite":
                self.todos = list((block.get("input") or {}).get("todos") or [])
                self.pending = True
        if self.pending and (self.last_write is None or self.clock() - self.last_write >= self.min_interval):
            self._write()

    def on_checklist(self, text: str) -> None:
        """The agent's Markdown checklist; only `- [ ]` and `- [x]` lines count."""
        todos = []
        for line in text.splitlines():
            if m := CHECK.match(line):
                todos.append(
                    {"content": m.group(2), "status": "pending" if m.group(1) == " " else "completed"}
                )
        self.todos, self.pending = todos, True
        if self.last_write is None or self.clock() - self.last_write >= self.min_interval:
            self._write()

    def close(self) -> None:
        if self.pending:
            self._write()

    def render(self) -> str:
        link = f"[{self.run_label}]({self.build_url})" if self.build_url else self.run_label
        lines = [f"**Factory progress** · {link} · {self.mode}", ""]
        for key, label in STAGES:
            state, note = self.states.get(key, ("todo", ""))
            if state == "failed":
                lines.append(f"- ❌ {label}" + (f" — {note}" if note else ""))
            else:
                mark = "x" if state == "done" else " "
                lines.append(f"- [{mark}] {label}" + (" *(working)*" if state == "running" else ""))
            if key == "agent":
                lines += self._todo_lines()
        return "\n".join(lines)[:MAX_BODY]

    def _todo_lines(self) -> list[str]:
        out = []
        for t in self.todos[:MAX_ITEMS]:
            text = " ".join(str(t.get("content", "")).split())[:MAX_ITEM]
            done = t.get("status") == "completed"
            working = " *(working)*" if t.get("status") == "in_progress" else ""
            out.append(f"  - [{'x' if done else ' '}] {text}{working}")
        if len(self.todos) > MAX_ITEMS:
            out.append(f"  - … {len(self.todos) - MAX_ITEMS} more items")
        return out

    def _write(self) -> None:
        body = self.render()
        try:  # progress is a courtesy: a Linear error must never fail the run
            if self.comment_id is None:
                self.comment_id = self.linear.comment(self.issue_id, body)
            else:
                self.linear.update_comment(self.comment_id, body)
        except Exception as e:  # noqa: BLE001
            print(f"progress: Linear write failed: {e}", flush=True)
        self.last_write = self.clock()
        self.pending = False


def watch_file(path, on_text, stop: threading.Event, interval: float = 15.0) -> None:
    """Call on_text with the file's text each time it changes, until stop is set; once more at the end."""
    last = None

    def check():
        nonlocal last
        try:
            text = path.read_text()
        except OSError:
            return
        if text and text != last:  # '' is a write caught between truncate and write
            last = text
            on_text(text)

    while not stop.wait(interval):
        check()
    check()
