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
    actions = plan([ticket("FLAB-1", {"factory"})], [], free_slots=2)
    assert ("start", "FLAB-1") in kinds(actions)
    start = next(a for a in actions if a.kind == "start")
    assert start.params == {"TICKET": "FLAB-1", "MODE": "new", "PR": ""}
    assert ("label", "FLAB-1") in kinds(actions)


def test_a_vague_ticket_gets_needs_info():
    actions = plan([ticket("FLAB-2", {"factory"}, description="make it better")], [], free_slots=2)
    assert ("start", "FLAB-2") not in kinds(actions)
    label = next(a for a in actions if a.kind == "label")
    assert label.add == {"factory-needs-info"} and label.remove == {"factory"}
    assert any(a.kind == "comment" for a in actions)


def test_a_ticket_already_running_is_left_alone():
    assert plan([ticket("FLAB-1", {"factory-running"})], [], free_slots=2) == []


def test_no_free_slot_starts_nothing():
    assert [a for a in plan([ticket("FLAB-1", {"factory"})], [], free_slots=0) if a.kind == "start"] == []


def test_wip_limit_blocks_new_tickets_but_not_rework():
    reviewing = [ticket(f"FLAB-{i}", {"factory-review"}) for i in range(10, 15)]
    prs = [pr(100 + i, f"FLAB-{i}") for i in range(10, 15)]
    prs[0].reviews = [{"id": 9, "state": "CHANGES_REQUESTED", "user": "andrey", "commit_id": "sha1"}]
    actions = plan(reviewing + [ticket("FLAB-1", {"factory"})], prs, free_slots=2, wip_limit=5)
    starts = [a for a in actions if a.kind == "start"]
    assert [s.params["MODE"] for s in starts] == ["rework"]
    assert starts[0].ticket == "FLAB-10"


def test_rework_runs_go_before_new_tickets():
    t = [ticket("FLAB-1", {"factory"}), ticket("FLAB-2", {"factory-review"})]
    p = pr(7, "FLAB-2", failed_checks=["ci / tests"])
    starts = [a for a in plan(t, [p], free_slots=1) if a.kind == "start"]
    assert [(s.ticket, s.params["MODE"]) for s in starts] == [("FLAB-2", "rework")]
    assert starts[0].params["PR"] == "7"


def test_a_handled_review_does_not_start_again():
    s = PrState(ticket="FLAB-2", handled_reviews=[9])
    p = pr(
        7,
        "FLAB-2",
        reviews=[{"id": 9, "state": "CHANGES_REQUESTED", "user": "a", "commit_id": "sha1"}],
        state_comment=s,
    )
    assert [
        a for a in plan([ticket("FLAB-2", {"factory-review"})], [p], free_slots=2) if a.kind == "start"
    ] == []


def test_red_checks_on_a_handled_sha_do_not_start_again():
    s = PrState(ticket="FLAB-2", handled_check_sha="sha1")
    p = pr(7, "FLAB-2", failed_checks=["ci"], state_comment=s)
    assert [
        a for a in plan([ticket("FLAB-2", {"factory-review"})], [p], free_slots=2) if a.kind == "start"
    ] == []


def test_a_conflict_starts_a_rework():
    p = pr(7, "FLAB-2", mergeable=False)
    starts = [a for a in plan([ticket("FLAB-2", {"factory-review"})], [p], free_slots=2) if a.kind == "start"]
    assert starts and starts[0].reason == "conflict"


def test_round_limit_fails_the_ticket():
    s = PrState(ticket="FLAB-2")
    s.rounds["ci"] = 2
    p = pr(7, "FLAB-2", failed_checks=["ci"], state_comment=s)
    actions = plan([ticket("FLAB-2", {"factory-review"})], [p], free_slots=2)
    assert not [a for a in actions if a.kind == "start"]
    label = next(a for a in actions if a.kind == "label")
    assert "factory-failed" in label.add


def test_ticket_budget_fails_the_ticket():
    s = PrState(ticket="FLAB-2")
    s.add_run(mode="new", cost=39.5, build="b", at="2026-12-03T10:00:00Z")
    s.add_run(mode="rework", cost=1.0, build="b", at="2026-12-03T11:00:00Z")
    p = pr(7, "FLAB-2", failed_checks=["ci"], state_comment=s)
    actions = plan([ticket("FLAB-2", {"factory-review"})], [p], free_slots=2)
    assert "factory-failed" in next(a for a in actions if a.kind == "label").add


def test_a_human_commit_hands_the_pr_over():
    p = pr(7, "FLAB-2", human_commit=True, failed_checks=["ci"])
    actions = plan([ticket("FLAB-2", {"factory-review"})], [p], free_slots=2)
    assert not [a for a in actions if a.kind == "start"]
    assert any(a.kind == "handover" for a in actions)


def test_merged_pr_mirrors_to_linear():
    p = pr(7, "FLAB-2", state="closed", merged=True)
    label = next(
        a for a in plan([ticket("FLAB-2", {"factory-review"})], [p], free_slots=2) if a.kind == "label"
    )
    assert label.add == {"factory-merged"}
    assert "factory-review" in label.remove


def test_closed_unmerged_pr_declines():
    p = pr(7, "FLAB-2", state="closed", merged=False)
    label = next(
        a for a in plan([ticket("FLAB-2", {"factory-review"})], [p], free_slots=2) if a.kind == "label"
    )
    assert label.add == {"factory-declined"}


def test_approval_is_mirrored():
    p = pr(7, "FLAB-2", approved=True)
    label = next(
        a for a in plan([ticket("FLAB-2", {"factory-review"})], [p], free_slots=2) if a.kind == "label"
    )
    assert label.add == {"factory-approved"}


def test_daily_cap_stops_new_runs():
    actions = plan([ticket("FLAB-1", {"factory"})], [], free_slots=2, runs_today=20)
    assert not [a for a in actions if a.kind == "start"]


def test_stop_label_never_starts():
    assert not [
        a
        for a in plan([ticket("FLAB-1", {"factory", "factory-stop"})], [], free_slots=2)
        if a.kind == "start"
    ]


def test_re_added_factory_clears_needs_info():
    actions = plan([ticket("FLAB-1", {"factory", "factory-needs-info"})], [], free_slots=2)
    assert ("start", "FLAB-1") in kinds(actions)
    label = next(a for a in actions if a.kind == "label")
    assert "factory-needs-info" in label.remove
