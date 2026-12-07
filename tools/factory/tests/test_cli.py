import json

from factory.cli import apply_actions, day_usage, free_slots
from factory.poll import Action, Ticket
from factory.state import PrState


class Rec:
    def __init__(self):
        self.calls = []

    def relabel(self, i, add, remove):
        self.calls.append(("relabel", i, sorted(add), sorted(remove)))

    def comment(self, *a):
        self.calls.append(("comment", *a))

    def edit_comment(self, *a):
        self.calls.append(("edit", *a))


def test_apply_writes_starts_to_a_file_and_calls_linear(tmp_path):
    lin, gh = Rec(), Rec()
    actions = [
        Action("label", "FLA-1", "id1", add={"factory-running"}, remove={"factory"}),
        Action("start", "FLA-1", "id1", params={"TICKET": "FLA-1", "MODE": "new", "PR": ""}),
        Action("comment", "FLA-2", "id2", text="Not ready"),
    ]
    out = tmp_path / "starts.json"
    apply_actions(actions, lin, gh, out, prs={})
    assert json.loads(out.read_text()) == [{"TICKET": "FLA-1", "MODE": "new", "PR": ""}]
    assert ("relabel", "id1", ["factory-running"], ["factory"]) in lin.calls
    assert ("comment", "id2", "Not ready") in lin.calls


def test_apply_handover_marks_the_state(tmp_path):
    from factory.poll import PrView

    view = PrView(
        number=7,
        ticket="FLA-2",
        branch="b",
        head_sha="s",
        state="open",
        merged=False,
        mergeable=True,
        failed_checks=[],
        pending_checks=False,
        reviews=[],
        approved=False,
        human_commit=True,
        state_comment=PrState(ticket="FLA-2"),
        state_comment_id=99,
    )
    lin, gh = Rec(), Rec()
    apply_actions(
        [Action("handover", "FLA-2", "id2", pr=7, text="Handed over")],
        lin,
        gh,
        tmp_path / "s.json",
        prs={7: view},
    )
    edit = next(c for c in gh.calls if c[0] == "edit")
    assert edit[1] == 99 and '"handed_over": true' in edit[2]
    assert ("comment", "id2", "Handed over") in lin.calls


def test_free_slots_counts_running_tickets():
    t = [
        Ticket("a", "FLA-1", "", "", {"factory-running"}),
        Ticket("b", "FLA-2", "", "", {"factory-review"}),
    ]
    assert free_slots(t, pool=2) == 1


def test_day_usage_sums_runs_from_pr_states():
    s1, s2 = PrState(ticket="A"), PrState(ticket="B")
    s1.add_run(mode="new", cost=2.0, build="", at="2026-12-03T01:00:00Z")
    s2.add_run(mode="new", cost=3.0, build="", at="2026-12-03T09:00:00Z")
    s2.add_run(mode="new", cost=9.0, build="", at="2026-12-02T09:00:00Z")
    assert day_usage([s1, s2], "2026-12-03") == (2, 5.0)


def test_dry_run_prints_the_plan_and_writes_nothing(tmp_path, capsys):
    lin, gh = Rec(), Rec()
    actions = [
        Action("label", "FLA-1", "id1", add={"factory-running"}, remove={"factory"}),
        Action("start", "FLA-1", "id1", params={"TICKET": "FLA-1", "MODE": "new", "PR": ""}),
        Action("comment", "FLA-2", "id2", text="Not ready"),
    ]
    out = tmp_path / "starts.json"
    apply_actions(actions, lin, gh, out, prs={}, dry_run=True)
    assert lin.calls == [] and gh.calls == []
    assert json.loads(out.read_text()) == []  # a dry run starts nothing
    printed = capsys.readouterr().out
    assert "FLA-1" in printed and "start" in printed and "DRY RUN" in printed


def test_preview_up_over_the_cap_writes_a_failed_summary(tmp_path, monkeypatch):
    from factory import cli, preview

    class Full:
        def up(self, pr, sha, bundle):
            raise preview.PreviewError("3 previews are live (pr-1, pr-2, pr-3); the cap is 3")

    monkeypatch.setattr(cli, "_previews", lambda: Full())
    rc = cli.main(["preview", "up", "--pr", "7", "--sha", "abc123def4567890", "--out", str(tmp_path)])
    assert rc == 1
    text = (tmp_path / "summary.md").read_text()
    assert "3 previews are live" in text
    assert json.loads((tmp_path / "result.json").read_text())["ok"] is False


def _view(number, sha="abc", preview_sha=""):
    from factory.poll import PrView

    return PrView(
        number=number,
        ticket="FLA-1",
        branch="b",
        head_sha=sha,
        state="open",
        merged=False,
        mergeable=True,
        failed_checks=[],
        pending_checks=False,
        reviews=[],
        approved=False,
        human_commit=False,
        state_comment=PrState(ticket="FLA-1", preview_sha=preview_sha),
        state_comment_id=55,
    )


def test_apply_a_preview_starts_the_job_and_records_the_sha(tmp_path):
    lin, gh = Rec(), Rec()
    out = tmp_path / "starts.json"
    params = {"JOB": "factory/factory-preview", "ACTION": "up", "PR": "7", "SHA": "abc"}
    apply_actions([Action("preview", "FLA-1", "id1", pr=7, params=params)], lin, gh, out, prs={7: _view(7)})
    assert json.loads(out.read_text()) == [params]
    edit = next(c for c in gh.calls if c[0] == "edit")
    assert edit[1] == 55 and '"preview_sha": "abc"' in edit[2]


def test_apply_a_preview_down_terminates_and_forgets_the_sha(tmp_path):
    lin, gh = Rec(), Rec()
    downs = []
    view = _view(7, preview_sha="abc")
    apply_actions(
        [Action("preview_down", "FLA-1", "id1", pr=7)],
        lin,
        gh,
        tmp_path / "s.json",
        prs={7: view},
        preview_down=lambda pr: downs.append(pr) or ["i-1"],
    )
    assert downs == [7]
    assert view.state_comment.preview_sha == ""
    assert any(c[0] == "edit" and '"preview_sha": ""' in c[2] for c in gh.calls)
