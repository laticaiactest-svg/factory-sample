"""A thin GitHub REST client and the mapping from API data to the poll's PrView.

The token comes from Jenkins: the factory GitHub App credential gives a short-lived installation token
as GH_TOKEN for one build. This code never sees the App's private key.
"""

import json
import os
import re
import urllib.request

from factory import config
from factory.poll import PrView
from factory.state import PrState, parse_state

API = "https://api.github.com"


class GitHub:
    def __init__(self, token: str | None = None, repo: str = config.REPO):
        self.token = token or os.environ["GH_TOKEN"]
        self.repo = repo

    def call(self, method: str, path: str, body: dict | None = None):
        url = path if path.startswith("http") else f"{API}{path.replace('{repo}', self.repo)}"
        req = urllib.request.Request(
            url, method=method, data=json.dumps(body).encode() if body is not None else None
        )
        req.add_header("Authorization", f"Bearer {self.token}")
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None

    def get(self, path: str):
        return self.call("GET", path)

    # --- reads used by the poll
    def factory_prs(self, limit: int = 50) -> list[dict]:
        prs = self.get(f"/repos/{{repo}}/pulls?state=all&per_page={limit}&sort=updated&direction=desc")
        return [p for p in prs if p["head"]["ref"].startswith(config.BRANCH_PREFIX)]

    def writers(self) -> set[str]:
        users = self.get("/repos/{repo}/collaborators?per_page=100")
        return {u["login"] for u in users if u.get("permissions", {}).get("push")}

    def view(self, pr: dict, writers: set[str]) -> PrView:
        n = pr["number"]
        full = self.get(f"/repos/{{repo}}/pulls/{n}")  # `mergeable` is only on the single-PR call
        sha = full["head"]["sha"]
        return pr_view(
            full,
            commits=self.get(f"/repos/{{repo}}/pulls/{n}/commits?per_page=100"),
            check_runs=self.get(f"/repos/{{repo}}/commits/{sha}/check-runs?per_page=100")["check_runs"],
            reviews=self.get(f"/repos/{{repo}}/pulls/{n}/reviews?per_page=100"),
            issue_comments=self.get(f"/repos/{{repo}}/issues/{n}/comments?per_page=100"),
            writers=writers,
        )

    # --- writes used by the run
    def open_pr(self, branch: str, title: str, body: str) -> dict:
        return self.call(
            "POST", "/repos/{repo}/pulls", {"head": branch, "base": "main", "title": title, "body": body}
        )

    def comment(self, number: int, body: str) -> dict:
        return self.call("POST", f"/repos/{{repo}}/issues/{number}/comments", {"body": body})

    def edit_comment(self, comment_id: int, body: str) -> None:
        self.call("PATCH", f"/repos/{{repo}}/issues/comments/{comment_id}", {"body": body})

    def reply_review_comment(self, number: int, comment_id: int, body: str) -> None:
        self.call("POST", f"/repos/{{repo}}/pulls/{number}/comments/{comment_id}/replies", {"body": body})

    def add_labels(self, number: int, labels: list[str]) -> None:
        self.call("POST", f"/repos/{{repo}}/issues/{number}/labels", {"labels": labels})

    def request_review(self, number: int, users: list[str]) -> None:
        if users:
            self.call("POST", f"/repos/{{repo}}/pulls/{number}/requested_reviewers", {"reviewers": users})

    def review_comments(self, number: int) -> list[dict]:
        return self.get(f"/repos/{{repo}}/pulls/{number}/comments?per_page=100")

    def check_run_text(self, sha: str) -> list[dict]:
        runs = self.get(f"/repos/{{repo}}/commits/{sha}/check-runs?per_page=100")["check_runs"]
        return [
            {
                "name": r["name"],
                "summary": (r.get("output") or {}).get("summary") or "",
                "text": ((r.get("output") or {}).get("text") or "")[:4000],
                "url": r.get("html_url", ""),
            }
            for r in runs
            if r.get("conclusion") in ("failure", "timed_out", "cancelled")
        ]


def _ticket_from_branch(branch: str) -> str:
    m = re.match(re.escape(config.BRANCH_PREFIX) + r"([a-z]+-\d+)", branch)
    return m.group(1).upper() if m else ""


def pr_view(pr, commits, check_runs, reviews, issue_comments, writers) -> PrView:
    sha = pr["head"]["sha"]
    human = False
    for c in commits:
        login = (c.get("author") or {}).get("login") or c["commit"]["author"]["name"]
        is_merge = len(c.get("parents", [])) > 1  # merging main into the branch is not a handover
        if login not in config.FACTORY_BOTS and not is_merge:
            human = True
    state, state_id = None, None
    for cm in issue_comments:
        if cm["user"]["login"] in config.FACTORY_BOTS and (s := parse_state(cm["body"])):
            state, state_id = s, cm["id"]
    ticket = _ticket_from_branch(pr["head"]["ref"])
    counted = [
        {
            "id": r["id"],
            "state": r["state"],
            "user": r["user"]["login"],
            "commit_id": r.get("commit_id"),
            "body": r.get("body") or "",
        }
        for r in reviews
        if r["user"]["login"] in writers
    ]
    return PrView(
        number=pr["number"],
        ticket=ticket,
        branch=pr["head"]["ref"],
        head_sha=sha,
        state=pr["state"],
        merged=bool(pr.get("merged_at")),
        mergeable=pr.get("mergeable"),
        failed_checks=[
            r["name"] for r in check_runs if r.get("conclusion") in ("failure", "timed_out", "cancelled")
        ],
        pending_checks=any(r.get("status") != "completed" for r in check_runs),
        reviews=counted,
        approved=any(r["state"] == "APPROVED" and r["commit_id"] == sha for r in counted),
        human_commit=human,
        state_comment=state or PrState(ticket=ticket),
        state_comment_id=state_id,
    )
