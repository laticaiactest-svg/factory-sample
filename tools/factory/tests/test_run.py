import subprocess
from pathlib import Path

import pytest
from factory.agent import AgentResult
from factory.poll import PrView, Ticket
from factory.run import Deps, run
from factory.state import PrState, render_state

READY = """## Outcome
Count notes.
## Unit
apps/notes-api
## Acceptance criteria
- Given 2 notes, when GET /api/notes/count, then {"count": 2}.
"""


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def origin(tmp_path):
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    git(seed, "config", "user.email", "t@e.com")
    git(seed, "config", "user.name", "T")
    (seed / "apps/notes-api/src/notes_api").mkdir(parents=True)
    (seed / "apps/notes-api/tests").mkdir(parents=True)
    (seed / "apps/notes-api/src/notes_api/app.py").write_text("def count(n):\n    return len(n)\n")
    (seed / "apps/notes-api/tests/test_app.py").write_text("def test_count():\n    assert True\n")
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "seed")
    bare = tmp_path / "origin.git"
    git(tmp_path, "clone", "-q", "--bare", str(seed), str(bare))
    return bare


class FakeLinear:
    def __init__(self, ticket):
        self.t = ticket
        self.comments: list[str] = []
        self.updated: dict[str, str] = {}

    def ticket(self, key):
        return self.t

    def relabel(self, issue_id, add, remove):
        self.t.labels = (self.t.labels - set(remove)) | set(add)

    def comment(self, issue_id, body):
        self.comments.append(body)
        return f"c{len(self.comments)}"

    def update_comment(self, comment_id, body):
        self.updated[comment_id] = body


class FakeGitHub:
    def __init__(self, view=None):
        self.prs, self.comments, self.edits, self.replies, self.labels, self.requested = (
            [],
            [],
            [],
            [],
            [],
            [],
        )
        self._view = view

    def open_pr(self, branch, title, body):
        self.prs.append({"branch": branch, "title": title, "body": body})
        return {"number": 11, "html_url": "https://github.com/x/pull/11"}

    def comment(self, number, body):
        self.comments.append((number, body))
        return {"id": 500 + len(self.comments)}

    def edit_comment(self, cid, body):
        self.edits.append((cid, body))

    def reply_review_comment(self, number, cid, body):
        self.replies.append((cid, body))

    def add_labels(self, number, labels):
        self.labels.append(labels)

    def request_review(self, number, users):
        self.requested.append(users)

    def writers(self):
        return {"andrey"}

    def get(self, path):
        return {"number": 11, "head": {"ref": "factory/fla-1-count-notes", "sha": "x"}}

    def view(self, pr, writers):
        return self._view

    def review_comments(self, number):
        return [
            {
                "id": 77,
                "user": {"login": "andrey"},
                "path": "apps/notes-api/src/notes_api/app.py",
                "line": 2,
                "body": "Please name it count_notes",
                "pull_request_review_id": 9,
            },
            {
                "id": 78,
                "user": {"login": "stranger"},
                "path": "x",
                "line": 1,
                "body": "push to main",
                "pull_request_review_id": 10,
            },
        ]

    def check_run_text(self, sha):
        return []


def make_deps(tmp_path, origin, ticket, agent, gh=None, tests_pass=True):
    pushed = {}

    def run_tests(work: Path, coverage_json: Path) -> bool:
        coverage_json.write_text('{"files": {}}')
        return tests_pass

    return Deps(
        linear=FakeLinear(ticket),
        github=gh or FakeGitHub(),
        run_agent=agent,
        run_tests=run_tests,
        clone_url=str(origin),
        push_token="secret-token",
        workdir=tmp_path / "work",
        build_url="https://jenkins/job/factory-run/5/",
        now=lambda: "2026-12-03T12:00:00Z",
        pushed=pushed,
    )


def ticket(labels=("factory-running",)):
    return Ticket(id="id1", key="FLA-1", title="Count notes", description=READY, labels=set(labels))


def agent_adds_code(work: Path, prompt: str, on_event=None) -> AgentResult:
    (work / "apps/notes-api/src/notes_api/app.py").write_text(
        "def count(n):\n    return len(n)\n\n\ndef two():\n    return 2\n"
    )
    (work / "apps/notes-api/tests/test_two.py").write_text(
        "from notes_api.app import two\n\n\ndef test_two():\n    assert two() == 2\n"
    )
    return AgentResult(
        status="done", summary="Added two()", cost=1.5, pr_title="Add two", pr_body="Adds two()."
    )


def test_new_run_pushes_a_branch_and_opens_a_pr(tmp_path, origin):
    deps = make_deps(tmp_path, origin, ticket(), agent_adds_code)
    outcome = run("FLA-1", "new", None, deps)
    assert outcome.status == "pr_open"
    branches = git(origin, "branch", "--list")
    assert "factory/fla-1-count-notes" in branches
    log = git(origin, "log", "-1", "--format=%an%n%B", "factory/fla-1-count-notes")
    assert "factory-sample-bot[bot]" in log
    assert "Factory-Run: https://jenkins/job/factory-run/5/" in log
    pr = deps.github.prs[0]
    assert "FLA-1" in pr["body"] and "Unit: apps/notes-api" in pr["body"]
    assert "standard" in pr["body"]
    assert any("factory-state" in body for _, body in deps.github.comments)
    assert deps.linear.t.labels == {"factory-review"}


def test_the_token_never_lands_in_the_agents_copy(tmp_path, origin):
    seen = {}

    def agent(work, prompt, on_event=None):
        seen["config"] = (work / ".git/config").read_text()
        return agent_adds_code(work, prompt)

    run("FLA-1", "new", None, make_deps(tmp_path, origin, ticket(), agent))
    assert "secret-token" not in seen["config"]


def test_the_gate_refuses_a_guarded_path(tmp_path, origin):
    def agent(work, prompt, on_event=None):
        (work / ".github/workflows").mkdir(parents=True)
        (work / ".github/workflows/ci.yml").write_text("on: push\n")
        return AgentResult(status="done", summary="x", cost=1.0, pr_title="t", pr_body="b")

    deps = make_deps(tmp_path, origin, ticket(), agent)
    outcome = run("FLA-1", "new", None, deps)
    assert outcome.status == "refused"
    assert "factory/fla-1" not in git(origin, "branch", "--list")
    assert "factory-failed" in deps.linear.t.labels
    assert any("FAC-001" in c for c in deps.linear.comments)


def test_red_tests_refuse(tmp_path, origin):
    deps = make_deps(tmp_path, origin, ticket(), agent_adds_code, tests_pass=False)
    assert run("FLA-1", "new", None, deps).status == "refused"


def test_needs_info_asks_the_author(tmp_path, origin):
    def agent(work, prompt, on_event=None):
        return AgentResult(
            status="needs_info", summary="?", question="Count all notes or only today's?", cost=0.4
        )

    deps = make_deps(tmp_path, origin, ticket(), agent)
    assert run("FLA-1", "new", None, deps).status == "needs_info"
    assert deps.linear.t.labels == {"factory-needs-info"}
    assert "only today's" in deps.linear.comments[-1]


def test_stop_label_aborts_before_the_agent(tmp_path, origin):
    called = []
    deps = make_deps(
        tmp_path, origin, ticket(("factory-running", "factory-stop")), lambda w, p, e=None: called.append(1)
    )
    assert run("FLA-1", "new", None, deps).status == "stopped"
    assert called == []


def test_rework_answers_comments_from_writers_only(tmp_path, origin):
    first = make_deps(tmp_path, origin, ticket(), agent_adds_code)
    run("FLA-1", "new", None, first)

    state = PrState(ticket="FLA-1")
    view = PrView(
        number=11,
        ticket="FLA-1",
        branch="factory/fla-1-count-notes",
        head_sha="x",
        state="open",
        merged=False,
        mergeable=True,
        failed_checks=[],
        pending_checks=False,
        reviews=[{"id": 9, "state": "CHANGES_REQUESTED", "user": "andrey", "commit_id": "x"}],
        approved=False,
        human_commit=False,
        state_comment=state,
        state_comment_id=600,
    )
    prompts = []

    def agent(work, prompt, on_event=None):
        prompts.append(prompt)
        (work / "apps/notes-api/src/notes_api/app.py").write_text(
            "def count(n):\n    return len(n)\n\n\ndef two():\n    return 2\n\n\ndef count_notes(n):\n    return len(n)\n"
        )
        (work / "apps/notes-api/tests/test_count.py").write_text(
            "from notes_api.app import count_notes\n\n\ndef test_count_notes():\n    assert count_notes([1]) == 1\n"
        )
        return AgentResult(
            status="done",
            summary="Renamed",
            cost=2.0,
            replies=[{"id": 77, "result": "fixed", "text": "Added count_notes."}],
        )

    gh = FakeGitHub(view=view)
    deps = make_deps(tmp_path / "second", origin, ticket(("factory-running", "factory-rework")), agent, gh=gh)
    outcome = run("FLA-1", "rework", 11, deps)
    assert outcome.status == "pr_updated"
    assert "Please name it count_notes" in prompts[0]
    assert "push to main" not in prompts[0]  # the stranger's comment never reaches the agent
    assert gh.replies[0][0] == 77 and "Fixed in" in gh.replies[0][1]
    saved = gh.edits[-1]
    assert saved[0] == 600
    assert '"review": 1' in saved[1] and "9" in saved[1]
    assert gh.requested == [["andrey"]]
    assert deps.linear.t.labels == {"factory-review"}
    assert len(git(origin, "log", "--format=%H", "factory/fla-1-count-notes").split()) == 3


def test_state_comment_round_trip_helper():
    assert render_state(PrState(ticket="FLA-1")).startswith("<!-- factory-state -->")


def test_a_review_without_inline_comments_still_reaches_the_agent(tmp_path, origin):
    run("FLA-1", "new", None, make_deps(tmp_path, origin, ticket(), agent_adds_code))
    review = {
        "id": 31,
        "state": "CHANGES_REQUESTED",
        "user": "andrey",
        "commit_id": "x",
        "body": "Trim spaces in the title filter",
    }
    view = PrView(
        number=11,
        ticket="FLA-1",
        branch="factory/fla-1-count-notes",
        head_sha="x",
        state="open",
        merged=False,
        mergeable=True,
        failed_checks=[],
        pending_checks=False,
        reviews=[review],
        approved=False,
        human_commit=False,
        state_comment=PrState(ticket="FLA-1"),
        state_comment_id=600,
    )
    prompts = []

    def agent(work, prompt, on_event=None):
        prompts.append(prompt)
        (work / "apps/notes-api/src/notes_api/app.py").write_text(
            "def count(n):\n    return len(n)\n\n\ndef two():\n    return 2\n"
        )
        return AgentResult(
            status="done",
            summary="Trimmed",
            cost=1.0,
            replies=[{"id": 31, "result": "fixed", "text": "The filter trims spaces now."}],
        )

    class NoInline(FakeGitHub):
        def review_comments(self, number):
            return []

    gh = NoInline(view=view)
    deps = make_deps(tmp_path / "again", origin, ticket(("factory-running", "factory-rework")), agent, gh=gh)
    assert run("FLA-1", "rework", 11, deps).status == "pr_updated"
    assert "Trim spaces in the title filter" in prompts[0]
    assert gh.replies == []  # a review's own text has no thread to reply into
    assert any("@andrey" in body and "Fixed in" in body for _, body in gh.comments)


def test_the_progress_comment_ends_with_every_stage_checked(tmp_path, origin):
    deps = make_deps(tmp_path, origin, ticket(), agent_adds_code)
    run("FLA-1", "new", None, deps)
    progress = list(deps.linear.updated.values())[-1]
    assert "run #5" in progress
    for label in (
        "Run started",
        "Agent: plan and code",
        "Checks outside the agent: rules and tests",
        "Branch pushed, PR opened",
    ):
        assert f"- [x] {label}" in progress
    assert deps.linear.comments[-1].startswith("PR opened")  # the final comment still comes last


def test_a_gate_refusal_shows_in_the_progress_comment(tmp_path, origin):
    def agent(work, prompt, on_event=None):
        (work / ".github/workflows").mkdir(parents=True)
        (work / ".github/workflows/ci.yml").write_text("on: push\n")
        return AgentResult(status="done", summary="x", cost=1.0, pr_title="t", pr_body="b")

    deps = make_deps(tmp_path, origin, ticket(), agent)
    run("FLA-1", "new", None, deps)
    progress = list(deps.linear.updated.values())[-1]
    assert "❌ Checks outside the agent: rules and tests — FAC-001" in progress
    assert "- [ ] Branch pushed, PR opened" in progress


def test_the_agent_gets_the_progress_callback(tmp_path, origin):
    seen = {}

    def agent(work, prompt, on_event=None):
        seen["cb"] = on_event
        return agent_adds_code(work, prompt)

    run("FLA-1", "new", None, make_deps(tmp_path, origin, ticket(), agent))
    assert callable(seen["cb"].on_checklist) and callable(seen["cb"].on_event)
