"""factory-poll: read Linear and GitHub, then decide what to do. `plan` is pure; `apply` does the calls.

Order of work: mirror PR states to Linear, then rework runs, then new tickets (finish before you start).
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from factory import config
from factory.ready import check_ready
from factory.state import PrState

ACTIVE = {"factory-running", "factory-review", "factory-rework", "factory-approved"}
DONE = {"factory-merged", "factory-declined", "factory-failed"}


@dataclass
class Ticket:
    id: str
    key: str
    title: str
    description: str
    labels: set[str]
    url: str = ""
    updated_at: datetime | None = None


@dataclass
class PrView:
    number: int
    ticket: str
    branch: str
    head_sha: str
    state: str  # open | closed
    merged: bool
    mergeable: bool | None
    failed_checks: list[str]
    pending_checks: bool
    reviews: list[dict]  # {id, state, user, commit_id}
    approved: bool
    human_commit: bool
    state_comment: PrState
    state_comment_id: int | None = None


@dataclass
class Action:
    kind: str  # start | label | comment | handover | preview | preview_down
    ticket: str
    ticket_id: str = ""
    params: dict = field(default_factory=dict)
    add: set[str] = field(default_factory=set)
    remove: set[str] = field(default_factory=set)
    text: str = ""
    reason: str = ""
    pr: int | None = None


def is_stuck(t: Ticket, now: datetime | None) -> bool:
    return (
        now is not None
        and t.updated_at is not None
        and "factory-running" in t.labels
        and now - t.updated_at > timedelta(minutes=config.STUCK_MINUTES)
    )


def _label(t: Ticket, add: set[str], remove: set[str]) -> Action:
    return Action("label", t.key, t.id, add=add, remove=remove & t.labels)


def _signal(p: PrView) -> str | None:
    s = p.state_comment
    if p.mergeable is False and p.head_sha != s.handled_conflict_sha:
        return "conflict"
    if any(r["state"] == "CHANGES_REQUESTED" and r["id"] not in s.handled_reviews for r in p.reviews):
        return "review"
    if p.failed_checks and not p.pending_checks and p.head_sha != s.handled_check_sha:
        return "ci"
    return None


def plan(
    tickets: list[Ticket],
    prs: list[PrView],
    free_slots: int,
    wip_limit: int = config.WIP_LIMIT,
    runs_today: int = 0,
    cost_today: float = 0.0,
    now: datetime | None = None,
) -> list[Action]:
    actions: list[Action] = []
    by_key = {t.key: t for t in tickets}

    # A run that Jenkins killed (timeout, lost agent) never sets its final label: free the ticket.
    for t in tickets:
        if is_stuck(t, now):
            actions.append(_label(t, {"factory-failed"}, {"factory-running", "factory-rework"}))
            actions.append(
                Action(
                    "comment",
                    t.key,
                    t.id,
                    text=(
                        f"No factory run finished within {config.STUCK_MINUTES} minutes, so the run was lost "
                        "(for example a Jenkins timeout). A person must look; add `factory` again to retry."
                    ),
                )
            )
            t.labels = (t.labels - {"factory-running", "factory-rework"}) | {"factory-failed"}
    rework: list[tuple[Ticket, PrView, str]] = []

    for p in prs:
        t = by_key.get(p.ticket)
        if t is None:
            continue
        if p.state == "closed" and p.state_comment.preview_sha:
            actions.append(Action("preview_down", t.key, t.id, pr=p.number, reason="pr closed"))
        if "factory-stop" in t.labels:
            continue
        if p.merged:
            if "factory-merged" not in t.labels:
                actions.append(_label(t, {"factory-merged"}, ACTIVE))
            continue
        if p.state == "closed":
            if "factory-declined" not in t.labels:
                actions.append(_label(t, {"factory-declined"}, ACTIVE))
                actions.append(
                    Action("comment", t.key, t.id, text=f"A person closed PR #{p.number}. The factory stops.")
                )
            continue
        if p.state_comment.handed_over or "factory-running" in t.labels or t.labels & DONE:
            continue
        if p.human_commit:
            actions.append(
                Action(
                    "handover",
                    t.key,
                    t.id,
                    pr=p.number,
                    text="A person pushed to the branch. The PR is theirs now; the factory stops.",
                )
            )
            continue
        signal = _signal(p)
        if signal:
            used = p.state_comment.rounds.get(signal, 0)
            if used >= config.ROUND_LIMITS[signal]:
                actions.append(_label(t, {"factory-failed"}, ACTIVE))
                actions.append(
                    Action(
                        "comment",
                        t.key,
                        t.id,
                        text=f"{used} {signal} rounds did not fix PR #{p.number}. A person must take over.",
                    )
                )
            elif p.state_comment.total_cost >= config.TICKET_BUDGET_USD:
                actions.append(_label(t, {"factory-failed"}, ACTIVE))
                actions.append(
                    Action(
                        "comment",
                        t.key,
                        t.id,
                        text=(
                            f"The ticket used ${p.state_comment.total_cost:.2f} of ${config.TICKET_BUDGET_USD:.0f}. "
                            "The factory stops; a person must take over."
                        ),
                    )
                )
            else:
                rework.append((t, p, signal))
            continue
        if p.approved and "factory-approved" not in t.labels:
            actions.append(_label(t, {"factory-approved"}, set()))
        if p.head_sha != p.state_comment.preview_sha:
            # A rework is about to push again, so only a PR the factory is done with gets a preview.
            params = {"JOB": config.PREVIEW_JOB, "ACTION": "up", "PR": str(p.number), "SHA": p.head_sha}
            actions.append(Action("preview", t.key, t.id, pr=p.number, reason="new head", params=params))

    new: list[Ticket] = []
    for t in tickets:
        if "factory" not in t.labels or "factory-stop" in t.labels or t.labels & ACTIVE:
            continue
        ready = check_ready(t.description, config.UNITS)
        if ready.declined:
            actions.append(_label(t, {"factory-declined"}, {"factory"}))
            actions.append(Action("comment", t.key, t.id, text="Declined: " + "; ".join(ready.missing)))
        elif not ready.ok:
            actions.append(_label(t, {"factory-needs-info"}, {"factory"}))
            missing = "\n".join(f"- {m}" for m in ready.missing)
            actions.append(
                Action(
                    "comment",
                    t.key,
                    t.id,
                    text=(
                        f"The ticket is not ready for the factory. Missing:\n{missing}\n\n"
                        "Edit the ticket, then add the label `factory` again."
                    ),
                )
            )
        else:
            new.append(t)

    if runs_today >= config.DAY_RUNS or cost_today >= config.DAY_BUDGET_USD:
        return actions  # the daily cap: no new runs today, mirrors still happen

    slots = free_slots
    for t, p, signal in rework:
        if slots <= 0:
            break
        slots -= 1
        actions.append(_label(t, {"factory-running", "factory-rework"}, {"factory-review"}))
        actions.append(
            Action(
                "start",
                t.key,
                t.id,
                reason=signal,
                pr=p.number,
                params={"TICKET": t.key, "MODE": "rework", "PR": str(p.number)},
            )
        )

    waiting = sum(1 for t in tickets if "factory-review" in t.labels)
    for t in new:
        if slots <= 0 or waiting >= wip_limit:
            break
        slots -= 1
        actions.append(_label(t, {"factory-running"}, {"factory", "factory-needs-info", "factory-failed"}))
        actions.append(
            Action("start", t.key, t.id, reason="new", params={"TICKET": t.key, "MODE": "new", "PR": ""})
        )
    return actions
