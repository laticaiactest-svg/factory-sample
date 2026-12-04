"""A thin Linear GraphQL client. The key (LINEAR_API_KEY) comes from Jenkins for one build."""

import json
import os
import urllib.request
from datetime import datetime

from factory import config
from factory.poll import Ticket

API = "https://api.linear.app/graphql"

ISSUES = """
query($team: String!) {
  issues(first: 100, filter: {team: {key: {eq: $team}}, labels: {some: {name: {startsWith: "factory"}}}}) {
    nodes { id identifier title description url updatedAt labels { nodes { name } } }
  }
}"""
ISSUE = """
query($id: String!) { issue(id: $id) { id identifier title description url updatedAt labels { nodes { name } } } }"""
LABELS = """
query($team: String!) { issueLabels(first: 100, filter: {team: {key: {eq: $team}}}) { nodes { id name } } }"""


def ticket_from_node(node: dict) -> Ticket:
    return Ticket(
        id=node["id"],
        key=node["identifier"],
        title=node["title"],
        description=node.get("description") or "",
        labels={label["name"] for label in node["labels"]["nodes"]},
        url=node.get("url", ""),
        updated_at=datetime.fromisoformat(node["updatedAt"]) if node.get("updatedAt") else None,
    )


class Linear:
    def __init__(self, key: str | None = None, team: str = config.LINEAR_TEAM):
        self.key = key or os.environ["LINEAR_API_KEY"]
        self.team = team
        self._label_ids: dict[str, str] | None = None

    def query(self, query: str, variables: dict) -> dict:
        req = urllib.request.Request(API, data=json.dumps({"query": query, "variables": variables}).encode())
        req.add_header("Authorization", self.key)
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
        if data.get("errors"):
            raise RuntimeError(f"Linear: {data['errors']}")
        return data["data"]

    def tickets(self) -> list[Ticket]:
        return [ticket_from_node(n) for n in self.query(ISSUES, {"team": self.team})["issues"]["nodes"]]

    def ticket(self, key: str) -> Ticket:
        return ticket_from_node(self.query(ISSUE, {"id": key})["issue"])

    def label_ids(self) -> dict[str, str]:
        if self._label_ids is None:
            nodes = self.query(LABELS, {"team": self.team})["issueLabels"]["nodes"]
            self._label_ids = {n["name"]: n["id"] for n in nodes}
        return self._label_ids

    def relabel(self, issue_id: str, add: set[str], remove: set[str]) -> None:
        ids = self.label_ids()
        for name in sorted(add):
            self.query(
                "mutation($i: String!, $l: String!) { issueAddLabel(id: $i, labelId: $l) { success } }",
                {"i": issue_id, "l": ids[name]},
            )
        for name in sorted(remove):
            self.query(
                "mutation($i: String!, $l: String!) { issueRemoveLabel(id: $i, labelId: $l) { success } }",
                {"i": issue_id, "l": ids[name]},
            )

    def comment(self, issue_id: str, body: str) -> str:
        data = self.query(
            "mutation($i: String!, $b: String!) { commentCreate(input: {issueId: $i, body: $b}) { comment { id } } }",
            {"i": issue_id, "b": body},
        )
        return data["commentCreate"]["comment"]["id"]

    def update_comment(self, comment_id: str, body: str) -> None:
        self.query(
            "mutation($i: String!, $b: String!) { commentUpdate(id: $i, input: {body: $b}) { success } }",
            {"i": comment_id, "b": body},
        )
