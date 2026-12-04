from factory.github import pr_view
from factory.linear import ticket_from_node
from factory.state import PrState, render_state


def raw_pr(**kw):
    pr = {
        "number": 7,
        "state": "open",
        "merged_at": None,
        "mergeable": True,
        "head": {"ref": "factory/fla-2-count", "sha": "abc"},
    }
    pr.update(kw)
    return pr


def view(pr=None, commits=None, checks=None, reviews=None, comments=None):
    return pr_view(
        pr or raw_pr(),
        commits=commits
        or [{"author": {"login": "factory-sample-bot[bot]"}, "commit": {"author": {"name": "x"}}}],
        check_runs=checks or [],
        reviews=reviews or [],
        issue_comments=comments or [],
        writers={"andrey"},
    )


def test_ticket_key_comes_from_the_branch():
    assert view().ticket == "FLA-2"


def test_failed_and_pending_checks():
    v = view(
        checks=[
            {"name": "ci", "status": "completed", "conclusion": "failure"},
            {"name": "lint", "status": "in_progress", "conclusion": None},
        ]
    )
    assert v.failed_checks == ["ci"]
    assert v.pending_checks


def test_only_writers_reviews_count():
    reviews = [
        {"id": 1, "state": "CHANGES_REQUESTED", "user": {"login": "stranger"}, "commit_id": "abc"},
        {"id": 2, "state": "CHANGES_REQUESTED", "user": {"login": "andrey"}, "commit_id": "abc"},
    ]
    assert [r["id"] for r in view(reviews=reviews).reviews] == [2]


def test_approval_counts_only_on_the_head_commit():
    old = [{"id": 3, "state": "APPROVED", "user": {"login": "andrey"}, "commit_id": "old"}]
    head = [{"id": 4, "state": "APPROVED", "user": {"login": "andrey"}, "commit_id": "abc"}]
    assert not view(reviews=old).approved
    assert view(reviews=head).approved


def test_a_commit_by_a_person_is_a_handover():
    commits = [
        {"author": {"login": "factory-sample-bot[bot]"}, "commit": {"author": {"name": "bot"}}},
        {"author": {"login": "andrey"}, "commit": {"author": {"name": "Andrey"}}},
    ]
    assert view(commits=commits).human_commit


def test_merge_commits_from_main_are_not_a_handover():
    commits = [
        {"author": {"login": "factory-sample-bot[bot]"}, "commit": {"author": {"name": "b"}}},
        {"author": {"login": "andrey"}, "commit": {"author": {"name": "A"}}, "parents": [{}, {}]},
    ]
    assert not view(commits=commits).human_commit


def test_state_comment_is_read_from_the_factory_comment():
    s = PrState(ticket="FLA-2", handled_reviews=[2])
    comments = [
        {"id": 99, "user": {"login": "factory-sample-bot[bot]"}, "body": render_state(s)},
        {
            "id": 98,
            "user": {"login": "stranger"},
            "body": render_state(PrState(ticket="FLA-2", handed_over=True)),
        },
    ]
    v = view(comments=comments)
    assert v.state_comment.handled_reviews == [2]
    assert v.state_comment_id == 99


def test_merged_pr():
    v = view(pr=raw_pr(state="closed", merged_at="2026-12-03T10:00:00Z"))
    assert v.merged and v.state == "closed"


def test_linear_node_to_ticket():
    node = {
        "id": "u1",
        "identifier": "FLA-2",
        "title": "Count",
        "description": None,
        "url": "https://linear.app/x",
        "labels": {"nodes": [{"name": "factory"}, {"name": "bug"}]},
    }
    t = ticket_from_node(node)
    assert t.key == "FLA-2" and t.description == "" and t.labels == {"factory", "bug"}


def test_review_text_is_kept():
    reviews = [
        {
            "id": 5,
            "state": "CHANGES_REQUESTED",
            "user": {"login": "andrey"},
            "commit_id": "abc",
            "body": "Trim spaces",
        }
    ]
    assert view(reviews=reviews).reviews[0]["body"] == "Trim spaces"


def test_linear_node_carries_its_update_time():
    node = {
        "id": "u1",
        "identifier": "FLA-2",
        "title": "t",
        "description": "",
        "url": "",
        "updatedAt": "2026-12-04T21:22:24.013Z",
        "labels": {"nodes": []},
    }
    assert ticket_from_node(node).updated_at.isoformat() == "2026-12-04T21:22:24.013000+00:00"
