import json

from factory.progress import STAGES, Progress


class FakeLinear:
    def __init__(self):
        self.created: list[str] = []
        self.updates: list[tuple[str, str]] = []

    def comment(self, issue_id, body):
        self.created.append(body)
        return f"c{len(self.created)}"

    def update_comment(self, comment_id, body):
        self.updates.append((comment_id, body))


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def todo_event(*items):
    todos = [{"content": c, "status": s, "activeForm": c} for c, s in items]
    return json.dumps(
        {
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "name": "TodoWrite", "input": {"todos": todos}}]},
        }
    )


def progress(**kw):
    lin, clock = FakeLinear(), Clock()
    p = Progress(
        lin, "issue-1", run_label="run #5", build_url="https://jenkins/run/5/", mode="new", clock=clock, **kw
    )
    return p, lin, clock


def latest(lin):
    return lin.updates[-1][1] if lin.updates else lin.created[-1]


def test_the_first_stage_creates_one_comment_with_every_stage_unchecked():
    p, lin, _ = progress()
    p.stage("started", "done")
    assert len(lin.created) == 1
    body = lin.created[0]
    assert "**Factory progress**" in body and "run #5" in body and "https://jenkins/run/5/" in body
    assert "- [x] Run started" in body
    for _key, label in STAGES[1:]:
        assert f"- [ ] {label}" in body


def test_later_stages_edit_the_same_comment():
    p, lin, _ = progress()
    p.stage("started", "done")
    p.stage("agent", "running")
    p.stage("agent", "done")
    assert len(lin.created) == 1
    assert {cid for cid, _ in lin.updates} == {"c1"}
    assert "- [x] Agent: plan and code" in latest(lin)


def test_the_agents_checklist_appears_nested_under_the_agent_stage():
    p, lin, clock = progress()
    p.stage("started", "done")
    p.stage("agent", "running")
    clock.t = 61
    p.on_event(
        todo_event(
            ("Write a failing test", "completed"), ("Add the filter", "in_progress"), ("Run ruff", "pending")
        )
    )
    body = latest(lin)
    assert "  - [x] Write a failing test" in body
    assert "  - [ ] Add the filter *(working)*" in body
    assert "  - [ ] Run ruff" in body


def test_checklist_updates_are_throttled_but_never_lost():
    p, lin, clock = progress()
    p.stage("started", "done")
    sent = len(lin.updates)
    clock.t = 10
    p.on_event(todo_event(("Step one", "in_progress")))
    assert len(lin.updates) == sent  # within a minute of the last write: held back
    clock.t = 20
    p.on_event(todo_event(("Step one", "completed")))
    assert len(lin.updates) == sent
    p.close()
    assert "  - [x] Step one" in latest(lin)


def test_a_stage_change_is_written_at_once_even_inside_the_minute():
    p, lin, clock = progress()
    p.stage("started", "done")
    clock.t = 5
    p.stage("agent", "running")
    assert "*(working)*" in latest(lin)


def test_a_failed_stage_shows_the_reason():
    p, lin, _ = progress()
    p.stage("started", "done")
    p.stage("checks", "failed", "FAC-001 guarded path .github/workflows/ci.yml")
    assert (
        "- ❌ Checks outside the agent: rules and tests — FAC-001 guarded path .github/workflows/ci.yml"
        in latest(lin)
    )


def test_other_events_and_bad_lines_are_ignored():
    p, lin, _ = progress()
    p.stage("started", "done")
    before = latest(lin)
    p.on_event("not json")
    p.on_event(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "cat .env"}}]
                },
            }
        )
    )
    p.on_event(
        json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": "SECRET=1"}]}})
    )
    p.close()
    assert latest(lin) == before  # tool calls other than TodoWrite and tool results never reach Linear


def test_a_long_checklist_is_capped():
    p, lin, clock = progress()
    p.stage("started", "done")
    clock.t = 100
    p.on_event(todo_event(*[("x" * 500, "pending")] * 40))
    body = latest(lin)
    assert len(body) <= 4000
    assert "more items" in body


def test_a_linear_error_never_breaks_the_run():
    class Broken(FakeLinear):
        def comment(self, issue_id, body):
            raise RuntimeError("Linear is down")

    p = Progress(Broken(), "issue-1", run_label="run #5", build_url="", mode="new", clock=Clock())
    p.stage("started", "done")  # no exception
    p.close()


def test_the_agents_checklist_file_becomes_the_nested_list():
    p, lin, clock = progress()
    p.stage("started", "done")
    clock.t = 100
    p.on_checklist("# Plan\n- [x] Write a failing test\n- [ ] Add the filter\n* [X] Run ruff\nsome note\n")
    body = latest(lin)
    assert "  - [x] Write a failing test" in body
    assert "  - [ ] Add the filter" in body
    assert "  - [x] Run ruff" in body
    assert "some note" not in body and "# Plan" not in body  # only checklist lines are copied


def test_watch_file_reports_each_change_once(tmp_path):
    import threading

    from factory.progress import watch_file

    f = tmp_path / "checklist.md"
    seen, stop = [], threading.Event()
    t = threading.Thread(target=watch_file, args=(f, seen.append, stop, 0.01))
    t.start()
    import time

    f.write_text("- [ ] a\n")
    time.sleep(0.1)
    f.write_text("- [x] a\n")
    time.sleep(0.1)
    stop.set()
    t.join()
    assert seen == ["- [ ] a\n", "- [x] a\n"]


def test_watch_file_skips_a_file_caught_empty_mid_write(tmp_path):
    """Writing truncates first: a read between truncate and write sees '' and must not post an empty checklist."""
    import threading

    from factory.progress import watch_file

    f = tmp_path / "checklist.md"
    f.write_text("")
    seen, stop = [], threading.Event()
    stop.set()
    watch_file(f, seen.append, stop, 0.01)
    f.write_text("- [x] a\n")
    watch_file(f, seen.append, stop, 0.01)
    assert seen == ["- [x] a\n"]
