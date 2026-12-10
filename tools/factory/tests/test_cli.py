import json
from types import SimpleNamespace

import pytest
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


def test_preview_up_over_the_cap_writes_a_failed_summary_before_any_build(tmp_path, monkeypatch):
    from factory import cli, preview

    class Full:
        def live(self, key):
            return []

        def ensure_room(self, key):
            raise preview.PreviewError("3 previews are live (pr-1, pr-2, pr-3); the cap is 3")

    monkeypatch.setattr(cli, "_previews", lambda: Full())
    monkeypatch.setattr(
        "factory.preview_bundle.build_base", lambda spec: pytest.fail("no build over the cap")
    )
    rc = cli.main(["preview", "up", "--pr", "7", "--sha", "abc123def4567890", "--out", str(tmp_path)])
    assert rc == 1
    assert "3 previews are live" in (tmp_path / "summary.md").read_text()
    assert json.loads((tmp_path / "result.json").read_text())["ok"] is False


def test_apply_a_preview_down_terminates_by_key(tmp_path):
    lin, gh = Rec(), Rec()
    downs = []
    apply_actions(
        [Action("preview_down", "FLA-1", "id1", pr=7, params={"KEY": "ticket-fla-1"})],
        lin,
        gh,
        tmp_path / "s.json",
        prs={},
        preview_down=lambda key: downs.append(key) or ["i-1"],
    )
    assert downs == ["ticket-fla-1"]


def test_an_old_state_comment_with_retired_fields_still_parses():
    from factory.state import MARK, parse_state

    body = f'{MARK}\n```json\n{{"ticket": "FLA-1", "preview_sha": "abc"}}\n```\n'
    assert parse_state(body).ticket == "FLA-1"


class CachingPreviews:
    """The preview client for `up`: a base cache that has `cached` or not, a VM that deploys fine."""

    def __init__(self, cached):
        from factory import preview

        self.cached = cached
        self.stored = []
        self.started = []
        self.preview = preview

    def live(self, key):
        return []

    def ensure_room(self, key):
        pass

    def cached_base(self, key):
        return self.cached

    def store_base(self, key, path, meta):
        self.stored.append(key)

    def start(self, key, base_key, base_images, instance_type=""):
        self.started.append((key, base_key, base_images, instance_type))
        return self.preview.Vm("i-1", "10.40.0.9", "run")

    def base_images(self, key):
        return ["postgres:17"]

    def deploy(self, key, payload):
        return self.preview.Result(True, {"status": "ready"}, "i-1", "http://10.40.0.9:30080")


def _up(tmp_path, monkeypatch, previews, built):
    from factory import cli

    monkeypatch.setattr(cli, "_previews", lambda: previews)
    monkeypatch.setattr("factory.preview_bundle.base_key", lambda spec: "0123456789abcdef")
    monkeypatch.setattr(
        "factory.preview_bundle.build_base", lambda spec: built.append(1) or {"base_images": ["pg"]}
    )
    monkeypatch.setattr("factory.preview_bundle.build_payload", lambda spec, base: {})
    config = SimpleNamespace(instance_type="m6i.xlarge")
    monkeypatch.setattr("factory.preview_app.load", lambda repo, app: config)
    return cli.main(["preview", "up", "--pr", "7", "--sha", "abc123def4567890", "--out", str(tmp_path)])


def test_preview_up_with_a_cached_base_builds_no_base(tmp_path, monkeypatch):
    built = []
    previews = CachingPreviews(cached={"base_images": ["postgres:17"]})
    assert _up(tmp_path, monkeypatch, previews, built) == 0
    assert built == [] and previews.stored == []
    # The VM size comes from the app's preview.toml.
    assert previews.started == [("pr-7", "0123456789abcdef", ["postgres:17"], "m6i.xlarge")]


def test_preview_up_without_a_cached_base_builds_and_stores_it(tmp_path, monkeypatch):
    built = []
    previews = CachingPreviews(cached=None)
    assert _up(tmp_path, monkeypatch, previews, built) == 0
    assert built == [1] and previews.stored == ["0123456789abcdef"]
    assert previews.started == [("pr-7", "0123456789abcdef", ["pg"], "m6i.xlarge")]
