"""factory-run: one run for one ticket (MODE=new) or one rework round on its PR (MODE=rework).

Steps: read the ticket → prepare a clean copy → the agent in a container → the gate (rules + tests,
outside the container) → commit and push → open or update the PR → mirror to Linear.
"""

import base64
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from check.diff import read_diff
from check.policy import Change, risk_class
from check.rules import run_rules

from factory import config
from factory.agent import AgentResult, build_prompt
from factory.poll import _signal
from factory.progress import Progress
from factory.ready import check_ready
from factory.state import PrState, render_state

BOT_NAME = "factory-sample-bot[bot]"
# GitHub links a commit to the bot account by this address (bot user 364626388, App 6050968).
BOT_EMAIL = "364626388+factory-sample-bot[bot]@users.noreply.github.com"


@dataclass
class Deps:
    linear: object
    github: object
    run_agent: Callable[[Path, str], AgentResult]
    run_tests: Callable[[Path, Path], bool]
    clone_url: str
    push_token: str
    workdir: Path
    build_url: str
    now: Callable[[], str]
    pushed: dict = field(default_factory=dict)


@dataclass
class Outcome:
    status: str  # pr_open | pr_updated | refused | needs_info | declined | failed | stopped
    detail: str = ""
    pr: int | None = None
    ui_changed: bool = False
    cost: float = 0.0


def _git(work: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=work, check=check, capture_output=True, text=True)


def _slug(title: str) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", title.lower())[:5])


def _push(deps: Deps, work: Path, branch: str) -> None:
    """Push with the token in a one-time header. The agent's copy never stores the token."""
    args = ["push", "origin", f"HEAD:refs/heads/{branch}"]
    if deps.push_token and deps.clone_url.startswith("https://"):
        basic = base64.b64encode(f"x-access-token:{deps.push_token}".encode()).decode()
        args = ["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}", *args]
    _git(work, *args)


def _finish(deps: Deps, t, add: set[str], comment: str | None = None) -> None:
    deps.linear.relabel(t.id, add, {"factory-running", "factory-rework"} & t.labels)
    if comment:
        deps.linear.comment(t.id, comment)


def run(ticket_key: str, mode: str, pr_number: int | None, deps: Deps) -> Outcome:
    t = deps.linear.ticket(ticket_key)
    if "factory-stop" in t.labels:
        _finish(deps, t, set(), "Stopped: the ticket has `factory-stop`.")
        return Outcome("stopped")
    progress = Progress(deps.linear, t.id, _run_label(deps.build_url), deps.build_url, mode)
    progress.stage("started", "done")
    try:
        return _run(t, ticket_key, mode, pr_number, deps, progress)
    finally:
        progress.close()


def _run_label(build_url: str) -> str:
    number = build_url.rstrip("/").rsplit("/", 1)[-1]
    return f"run #{number}" if number.isdigit() else "run"


def _run(t, ticket_key: str, mode: str, pr_number: int | None, deps: Deps, progress: Progress) -> Outcome:
    ready = check_ready(t.description, None)
    unit = ready.unit or ""

    work = deps.workdir
    if work.exists():
        shutil.rmtree(work)
    work.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", deps.clone_url, str(work)], check=True, capture_output=True)
    _git(work, "config", "user.name", BOT_NAME)
    _git(work, "config", "user.email", BOT_EMAIL)

    feedback: list[dict] = []
    view = None
    signal = None
    if mode == "new":
        branch = f"{config.BRANCH_PREFIX}{ticket_key.lower()}-{_slug(t.title)}"
        _git(work, "checkout", "-q", "-b", branch)
    else:
        writers = deps.github.writers()
        view = deps.github.view(deps.github.get(f"/repos/{{repo}}/pulls/{pr_number}"), writers)
        branch = view.branch
        _git(work, "checkout", "-q", branch)
        signal = _signal(view) or "review"
        feedback = _feedback(deps, view, writers, signal, work)
    base = _git(work, "merge-base", "HEAD", "origin/main").stdout.strip()

    prompt = build_prompt(ticket_key, t.title, t.description, unit, feedback)
    progress.stage("agent", "running")
    result = deps.run_agent(work, prompt, progress)
    cost = result.cost
    reasons = {
        "needs_info": "it needs an answer",
        "needs_reason": "it needs an answer",
        "declined": "it declined",
    }
    if result.status == "done":
        progress.stage("agent", "done")
    else:
        progress.stage("agent", "failed", reasons.get(result.status, "it failed"))

    if result.status in ("needs_info", "needs_reason"):
        _finish(
            deps,
            t,
            {"factory-needs-info"} if mode == "new" else {"factory-review"},
            f"The factory needs an answer before it goes on:\n\n{result.question or result.summary}",
        )
        return Outcome("needs_info", result.question, cost=cost)
    if result.status == "declined":
        _finish(deps, t, {"factory-declined"}, f"Declined by the agent: {result.summary}")
        return Outcome("declined", result.summary, cost=cost)
    if result.status != "done":
        _finish(deps, t, {"factory-failed"}, f"The run failed: {result.summary}\n\nRun: {deps.build_url}")
        return Outcome("failed", result.summary, cost=cost)

    # The gate: our own checks, outside the container. We do not trust the agent's report.
    progress.stage("checks", "running")
    if _git(work, "diff", "--name-only", "--diff-filter=U").stdout.strip() or _has_markers(work):
        return _refuse(deps, t, "Merge conflict markers are still in the files.", cost, progress)
    _git(work, "add", "-A")
    if not _git(work, "diff", "--cached", "--name-only").stdout.strip() and mode == "new":
        return _refuse(deps, t, "The agent changed no file.", cost, progress)
    trailer = f"\n\nTicket: {ticket_key}\nFactory-Run: {deps.build_url}"
    title = result.pr_title or t.title
    message = (f"{ticket_key}: {title}" if mode == "new" else f"{ticket_key}: rework ({signal})") + trailer
    _git(work, "commit", "-q", "--no-verify", "-m", message, check=False)  # also completes a merge

    coverage = work.parent / f"{work.name}-coverage.json"
    rules = run_rules(read_diff(work, base, "HEAD"), unit=unit)
    if rules.blocked:
        listed = "\n".join(f"- {f.rule} `{f.path}`: {f.message}" for f in rules.findings)
        return _refuse(deps, t, f"The gate found:\n{listed}", cost, progress)
    if not deps.run_tests(work, coverage):
        return _refuse(deps, t, "The tests fail outside the container.", cost, progress)
    rules = run_rules(read_diff(work, base, "HEAD"), unit=unit, coverage_file=coverage)
    if rules.blocked:
        listed = "\n".join(f"- {f.rule} `{f.path}`: {f.message}" for f in rules.findings)
        return _refuse(deps, t, f"The gate found:\n{listed}", cost, progress)

    progress.stage("checks", "done")
    decision = risk_class(Change(paths=rules.facts["paths"], authors=[BOT_NAME], facts=rules.facts))
    _push(deps, work, branch)
    sha = _git(work, "rev-parse", "--short", "HEAD").stdout.strip()
    progress.stage("pushed", "done")

    if mode == "new":
        body = (
            f"Ticket: {ticket_key} {t.url}\nUnit: {unit}\nRisk class: {decision.name} "
            f"(auto-merge: {'yes' if decision.auto_merge else 'no, a person approves'})\n\n"
            f"{result.pr_body or result.summary}\n\n"
            + "\n".join(f"- {r}" for r in decision.reasons)
            + f"\n\nFactory run: {deps.build_url}"
        )
        pr = deps.github.open_pr(branch, f"{ticket_key}: {title}", body)
        number = pr["number"]
        deps.github.add_labels(number, ["factory", f"risk-{decision.name}"])
        state = PrState(ticket=ticket_key)
        state.add_run(mode="new", cost=cost, build=deps.build_url, at=deps.now())
        deps.github.comment(number, render_state(state))
        _finish(deps, t, {"factory-review"}, f"PR opened: {pr.get('html_url', number)} ({decision.name}).")
        return Outcome("pr_open", pr=number, ui_changed=rules.facts["ui_changed"], cost=cost)

    # Rework: answer each comment, save the state, ask the reviewers again.
    review_authors = {r["id"]: r["user"] for r in view.reviews}
    for reply in result.replies:
        word = {
            "fixed": f"Fixed in `{sha}`",
            "question": "Question",
            "spec_change": "This changes the ticket",
        }
        text = f"{word[reply['result']]}: {reply['text']}"
        if reply["id"] in review_authors:  # a review's own text has no thread; answer on the PR
            deps.github.comment(pr_number, f"@{review_authors[reply['id']]} {text}")
        else:
            deps.github.reply_review_comment(pr_number, reply["id"], text)
    spec = [r for r in result.replies if r["result"] == "spec_change"]
    state = view.state_comment
    state.rounds[signal] = state.rounds.get(signal, 0) + 1
    state.handled_reviews += [r["id"] for r in view.reviews if r["state"] == "CHANGES_REQUESTED"]
    if signal == "ci":
        state.handled_check_sha = view.head_sha
    if signal == "conflict":
        state.handled_conflict_sha = view.head_sha
    state.add_run(mode=f"rework-{signal}", cost=cost, build=deps.build_url, at=deps.now())
    if view.state_comment_id:
        deps.github.edit_comment(view.state_comment_id, render_state(state))
    else:
        deps.github.comment(pr_number, render_state(state))
    deps.github.comment(
        pr_number, f"Rework round ({signal}) pushed `{sha}`: {result.summary}\n\nRun: {deps.build_url}"
    )
    asked = sorted({r["user"] for r in view.reviews if r["state"] == "CHANGES_REQUESTED"})
    deps.github.request_review(pr_number, asked)
    if spec:
        _finish(
            deps,
            t,
            {"factory-needs-info"},
            "A review asks for something the ticket does not say. Update the ticket:\n"
            + "\n".join(f"- {r['text']}" for r in spec),
        )
    else:
        _finish(deps, t, {"factory-review"}, f"Rework ({signal}) pushed to PR #{pr_number}.")
    return Outcome("pr_updated", pr=pr_number, ui_changed=rules.facts["ui_changed"], cost=cost)


def _has_markers(work: Path) -> bool:
    out = _git(work, "grep", "-l", "-E", "^(<<<<<<<|>>>>>>>) ", check=False).stdout
    return bool(out.strip())


def _refuse(deps: Deps, t, why: str, cost: float, progress: Progress) -> Outcome:
    lines = [ln.lstrip("- ") for ln in why.splitlines() if ln.strip()]
    progress.stage(
        "checks", "failed", lines[1] if len(lines) > 1 else lines[0]
    )  # the first finding, not the header
    _finish(
        deps,
        t,
        {"factory-failed"},
        f"The gate refused the change. Nothing was pushed.\n\n{why}\n\nRun: {deps.build_url}",
    )
    return Outcome("refused", why, cost=cost)


def _feedback(deps: Deps, view, writers: set[str], signal: str, work: Path) -> list[dict]:
    items: list[dict] = []
    if signal == "conflict":
        merged = _git(work, "merge", "--no-edit", "origin/main", check=False)
        items.append(
            {
                "id": 0,
                "kind": "conflict",
                "body": "The branch conflicts with main. `git merge origin/main` "
                "left conflict markers. Resolve them, keep both intents, and run the tests.\n"
                + merged.stdout,
            }
        )
    if signal == "ci":
        for c in deps.github.check_run_text(view.head_sha):
            items.append(
                {"id": 0, "kind": "failed_check", "body": f"{c['name']}: {c['summary']}\n{c['text']}"}
            )
    open_reviews = {r["id"] for r in view.reviews if r["state"] == "CHANGES_REQUESTED"}
    for r in view.reviews:  # the review's own text; view.reviews holds only writers' reviews
        if r["state"] == "CHANGES_REQUESTED" and r.get("body", "").strip():
            items.append({"id": r["id"], "kind": "review", "user": r["user"], "body": r["body"]})
    for c in deps.github.review_comments(view.number):
        if c["user"]["login"] in writers and c.get("pull_request_review_id") in open_reviews:
            items.append(
                {
                    "id": c["id"],
                    "kind": "review_comment",
                    "path": c.get("path"),
                    "line": c.get("line"),
                    "body": c["body"],
                }
            )
    return items
