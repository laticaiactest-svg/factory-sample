from factory.state import PrState, parse_state, render_state


def test_round_trip():
    s = PrState(ticket="FLAB-3")
    s.rounds["review"] = 2
    s.handled_reviews.append(55)
    s.add_run(mode="new", cost=1.25, build="https://jenkins/job/factory-run/7/", at="2026-12-03T10:00:00Z")
    body = render_state(s)
    assert body.startswith("<!-- factory-state -->")
    again = parse_state(body)
    assert again == s
    assert again.total_cost == 1.25


def test_parse_returns_none_for_other_comments():
    assert parse_state("Looks good to me") is None


def test_runs_on_a_day():
    s = PrState(ticket="FLAB-3")
    s.add_run(mode="new", cost=1.0, build="b1", at="2026-12-03T10:00:00Z")
    s.add_run(mode="rework", cost=2.0, build="b2", at="2026-12-04T01:00:00Z")
    assert s.runs_on("2026-12-03") == 1
    assert s.cost_on("2026-12-04") == 2.0
