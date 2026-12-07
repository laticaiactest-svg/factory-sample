from factory.poll import PrView, Ticket, plan
from factory.state import PrState

READY = """## Outcome
x
## Unit
apps/notes-api
## Acceptance criteria
- Given a, when b, then c.
"""


def ticket(key, labels, description=READY):
    return Ticket(
        id=f"id-{key}", key=key, title=f"Ticket {key}", description=description, labels=set(labels), url=""
    )


def pr(number, key, **kw):
    defaults = dict(
        head_sha="sha1",
        state="open",
        merged=False,
        mergeable=True,
        failed_checks=[],
        pending_checks=False,
        reviews=[],
        approved=False,
        human_commit=False,
        state_comment=PrState(ticket=key),
    )
    defaults.update(kw)
    return PrView(number=number, ticket=key, branch=f"factory/{key.lower()}", **defaults)


def kinds(actions):
    return [(a.kind, a.ticket) for a in actions]


def test_a_ready_ticket_starts_a_run():
    actions = plan([ticket("FLA-1", {"factory"})], [], free_slots=2)
    assert ("start", "FLA-1") in kinds(actions)
    start = next(a for a in actions if a.kind == "start")
    assert start.params == {"TICKET": "FLA-1", "MODE": "new", "PR": ""}
    assert ("label", "FLA-1") in kinds(actions)


def test_a_vague_ticket_gets_needs_info():
    actions = plan([ticket("FLA-2", {"factory"}, description="make it better")], [], free_slots=2)
    assert ("start", "FLA-2") not in kinds(actions)
    label = next(a for a in actions if a.kind == "label")
    assert label.add == {"factory-needs-info"} and label.remove == {"factory"}
    assert any(a.kind == "comment" for a in actions)


def test_a_ticket_already_running_is_left_alone():
    assert plan([ticket("FLA-1", {"factory-running"})], [], free_slots=2) == []


def test_no_free_slot_starts_nothing():
    assert [a for a in plan([ticket("FLA-1", {"factory"})], [], free_slots=0) if a.kind == "start"] == []


def test_wip_limit_blocks_new_tickets_but_not_rework():
    reviewing = [ticket(f"FLA-{i}", {"factory-review"}) for i in range(10, 15)]
    prs = [pr(100 + i, f"FLA-{i}") for i in range(10, 15)]
    prs[0].reviews = [{"id": 9, "state": "CHANGES_REQUESTED", "user": "andrey", "commit_id": "sha1"}]
    actions = plan(reviewing + [ticket("FLA-1", {"factory"})], prs, free_slots=2, wip_limit=5)
    starts = [a for a in actions if a.kind == "start"]
    assert [s.params["MODE"] for s in starts] == ["rework"]
    assert starts[0].ticket == "FLA-10"


def test_rework_runs_go_before_new_tickets():
    t = [ticket("FLA-1", {"factory"}), ticket("FLA-2", {"factory-review"})]
    p = pr(7, "FLA-2", failed_checks=["ci / tests"])
    starts = [a for a in plan(t, [p], free_slots=1) if a.kind == "start"]
    assert [(s.ticket, s.params["MODE"]) for s in starts] == [("FLA-2", "rework")]
    assert starts[0].params["PR"] == "7"


def test_a_handled_review_does_not_start_again():
    s = PrState(ticket="FLA-2", handled_reviews=[9])
    p = pr(
        7,
        "FLA-2",
        reviews=[{"id": 9, "state": "CHANGES_REQUESTED", "user": "a", "commit_id": "sha1"}],
        state_comment=s,
    )
    assert [
        a for a in plan([ticket("FLA-2", {"factory-review"})], [p], free_slots=2) if a.kind == "start"
    ] == []


def test_red_checks_on_a_handled_sha_do_not_start_again():
    s = PrState(ticket="FLA-2", handled_check_sha="sha1")
    p = pr(7, "FLA-2", failed_checks=["ci"], state_comment=s)
    assert [
        a for a in plan([ticket("FLA-2", {"factory-review"})], [p], free_slots=2) if a.kind == "start"
    ] == []


def test_a_conflict_starts_a_rework():
    p = pr(7, "FLA-2", mergeable=False)
    starts = [a for a in plan([ticket("FLA-2", {"factory-review"})], [p], free_slots=2) if a.kind == "start"]
    assert starts and starts[0].reason == "conflict"


def test_round_limit_fails_the_ticket():
    s = PrState(ticket="FLA-2")
    s.rounds["ci"] = 2
    p = pr(7, "FLA-2", failed_checks=["ci"], state_comment=s)
    actions = plan([ticket("FLA-2", {"factory-review"})], [p], free_slots=2)
    assert not [a for a in actions if a.kind == "start"]
    label = next(a for a in actions if a.kind == "label")
    assert "factory-failed" in label.add


def test_ticket_budget_fails_the_ticket():
    s = PrState(ticket="FLA-2")
    s.add_run(mode="new", cost=39.5, build="b", at="2026-12-03T10:00:00Z")
    s.add_run(mode="rework", cost=1.0, build="b", at="2026-12-03T11:00:00Z")
    p = pr(7, "FLA-2", failed_checks=["ci"], state_comment=s)
    actions = plan([ticket("FLA-2", {"factory-review"})], [p], free_slots=2)
    assert "factory-failed" in next(a for a in actions if a.kind == "label").add


def test_a_human_commit_hands_the_pr_over():
    p = pr(7, "FLA-2", human_commit=True, failed_checks=["ci"])
    actions = plan([ticket("FLA-2", {"factory-review"})], [p], free_slots=2)
    assert not [a for a in actions if a.kind == "start"]
    assert any(a.kind == "handover" for a in actions)


def test_merged_pr_mirrors_to_linear():
    p = pr(7, "FLA-2", state="closed", merged=True)
    label = next(
        a for a in plan([ticket("FLA-2", {"factory-review"})], [p], free_slots=2) if a.kind == "label"
    )
    assert label.add == {"factory-merged"}
    assert "factory-review" in label.remove


def test_closed_unmerged_pr_declines():
    p = pr(7, "FLA-2", state="closed", merged=False)
    label = next(
        a for a in plan([ticket("FLA-2", {"factory-review"})], [p], free_slots=2) if a.kind == "label"
    )
    assert label.add == {"factory-declined"}


def test_approval_is_mirrored():
    p = pr(7, "FLA-2", approved=True)
    label = next(
        a for a in plan([ticket("FLA-2", {"factory-review"})], [p], free_slots=2) if a.kind == "label"
    )
    assert label.add == {"factory-approved"}


def test_daily_cap_stops_new_runs():
    actions = plan([ticket("FLA-1", {"factory"})], [], free_slots=2, runs_today=20)
    assert not [a for a in actions if a.kind == "start"]


def test_stop_label_never_starts():
    assert not [
        a for a in plan([ticket("FLA-1", {"factory", "factory-stop"})], [], free_slots=2) if a.kind == "start"
    ]


def test_re_added_factory_clears_needs_info():
    actions = plan([ticket("FLA-1", {"factory", "factory-needs-info"})], [], free_slots=2)
    assert ("start", "FLA-1") in kinds(actions)
    label = next(a for a in actions if a.kind == "label")
    assert "factory-needs-info" in label.remove


def test_a_run_silent_for_90_minutes_is_marked_failed():
    from datetime import UTC, datetime, timedelta

    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    stuck = ticket("FLA-9", {"factory-running"})
    stuck.updated_at = now - timedelta(minutes=91)
    actions = plan([stuck], [], free_slots=0, now=now)
    label = next(a for a in actions if a.kind == "label")
    assert label.add == {"factory-failed"} and label.remove == {"factory-running"}
    assert any(a.kind == "comment" and "90 minutes" in a.text for a in actions)


def test_a_recent_run_is_left_alone():
    from datetime import UTC, datetime, timedelta

    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    busy = ticket("FLA-9", {"factory-running", "factory-rework"})
    busy.updated_at = now - timedelta(minutes=30)
    assert plan([busy], [], free_slots=0, now=now) == []


def test_the_stuck_check_frees_the_slot_in_the_same_poll():
    from datetime import UTC, datetime, timedelta

    from factory.cli import free_slots

    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    stuck = ticket("FLA-9", {"factory-running"})
    stuck.updated_at = now - timedelta(hours=3)
    actions = plan(
        [stuck, ticket("FLA-1", {"factory"})], [], free_slots=free_slots([stuck], pool=1, now=now), now=now
    )
    assert ("start", "FLA-1") in [(a.kind, a.ticket) for a in actions]


# --- previews (Factory Preview Prototype, step 5) -------------------------------------------------------------


def previews(actions):
    return [a for a in actions if a.kind in ("preview", "preview_down")]


def test_an_open_pr_with_a_new_head_gets_a_preview():
    actions = plan([ticket("FLA-1", {"factory-review"})], [pr(7, "FLA-1", head_sha="abc")], free_slots=0)
    (p,) = previews(actions)
    assert p.kind == "preview" and p.pr == 7
    assert p.params == {"JOB": "factory/factory-preview", "ACTION": "up", "PR": "7", "SHA": "abc"}


def test_a_head_already_previewed_gets_no_new_preview():
    state = PrState(ticket="FLA-1", preview_sha="abc")
    actions = plan(
        [ticket("FLA-1", {"factory-review"})], [pr(7, "FLA-1", head_sha="abc", state_comment=state)], 0
    )
    assert previews(actions) == []


def test_no_preview_while_the_factory_still_works_on_the_pr():
    running = plan([ticket("FLA-1", {"factory-running"})], [pr(7, "FLA-1")], free_slots=2)
    rework = plan(
        [ticket("FLA-1", {"factory-review"})],
        [pr(7, "FLA-1", reviews=[{"id": 1, "state": "CHANGES_REQUESTED", "user": "a", "commit_id": "x"}])],
        free_slots=2,
    )
    assert previews(running) == [] and previews(rework) == []


def test_no_preview_for_a_pr_a_person_took_over():
    state = PrState(ticket="FLA-1", handed_over=True)
    actions = plan([ticket("FLA-1", {"factory-review"})], [pr(7, "FLA-1", state_comment=state)], free_slots=2)
    assert previews(actions) == []


def test_a_merged_or_closed_pr_loses_its_preview_once():
    state = PrState(ticket="FLA-1", preview_sha="abc")
    for kw in (dict(merged=True, state="closed"), dict(state="closed")):
        actions = plan([ticket("FLA-1", {"factory-review"})], [pr(7, "FLA-1", state_comment=state, **kw)], 0)
        (p,) = previews(actions)
        assert (p.kind, p.pr) == ("preview_down", 7)
    gone = PrState(ticket="FLA-1", preview_sha="")
    actions = plan(
        [ticket("FLA-1", {"factory-merged"})],
        [pr(7, "FLA-1", merged=True, state="closed", state_comment=gone)],
        0,
    )
    assert previews(actions) == []
