"""factory preview up/down/reap: one k3s VM per PR in the dev platform VPC (decision P1).

The job factory-preview runs `up` on a Jenkins agent. The agent builds the bundle (preview_bundle.py), puts it
in the preview bucket, and launches one VM from the launch template `latica-factory-preview`. The VM has no
instance profile; it gets two presigned URLs in its user data: GET for the bundle, PUT for its results. The agent
never connects to the VM (the agents' VPC has no route to it); it waits for the results object in S3.

Example: `up` for PR 7 at SHA abc123def456… writes previews/pr-7/abc123def456/<run>/bundle.tar, launches a VM tagged
latica:factory-preview=pr-7, and some minutes later reads results.tar.gz from the same folder. <run> is the
launch time, e.g. 20261207T201320Z.
"""

from __future__ import annotations

import io
import json
import shlex
import tarfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

LAUNCH_TEMPLATE = "latica-factory-preview"
TAG = "latica:factory-preview"
MAX_LIVE = 3  # previews at once; the prototype's cap (plan section 1)
URL_TTL_S = 3600  # the presigned URLs; the VM must finish within this time
WAIT_S = 15 * 60  # risk R6: a preview that is not ready in 15 minutes fails
POLL_S = 15
REAP_AFTER = timedelta(days=7)
NODE_PORT = 30080
LIVE_STATES = ["pending", "running", "stopping", "stopped"]


class PreviewError(Exception):
    pass


def keys(pr: int, sha: str, run: str) -> dict[str, str]:
    # One folder per launch: a second preview of the same commit must never read the first one's results.
    prefix = f"previews/pr-{pr}/{sha[:12]}/{run}/"
    return {"prefix": prefix, "bundle": prefix + "bundle.tar", "results": prefix + "results.tar.gz"}


def user_data(bundle_url: str, results_url: str) -> str:
    """The VM's whole start script. It stays tiny: the real work is bootstrap.sh inside the bundle."""
    return (
        "#!/bin/bash\n"
        "# factory preview: download the bundle, run its bootstrap. No AWS identity on this VM.\n"
        "set -euo pipefail\n"
        "mkdir -p /opt/preview && cd /opt/preview\n"
        f"curl -fsS --retry 5 -o bundle.tar {shlex.quote(bundle_url)}\n"
        "tar xf bundle.tar && rm bundle.tar\n"
        f"export RESULTS_URL={shlex.quote(results_url)}\n"
        "exec bash ./bootstrap.sh >/var/log/preview-bootstrap.log 2>&1\n"
    )


@dataclass
class Result:
    ok: bool
    status: dict
    instance_id: str = ""
    url: str = ""
    files: dict[str, bytes] = field(default_factory=dict)


def _read_results(data: bytes) -> tuple[dict, dict[str, bytes]]:
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar.getmembers():
            if member.isfile():
                files[member.name.removeprefix("./")] = tar.extractfile(member).read()
    return json.loads(files.get("status.json", b"{}") or b"{}"), files


@dataclass
class Preview:
    ec2: object
    s3: object
    bucket: str
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    sleep: Callable[[float], None] = time.sleep
    wait_s: int = WAIT_S
    poll_s: int = POLL_S

    def live(self, pr: int | None = None) -> list[dict]:
        value = f"pr-{pr}" if pr is not None else "*"
        filters = [
            {"Name": f"tag:{TAG}", "Values": [value]},
            {"Name": "instance-state-name", "Values": LIVE_STATES},
        ]
        found = self.ec2.describe_instances(Filters=filters)
        return [i for r in found["Reservations"] for i in r["Instances"]]

    def _terminate(self, ids: list[str]) -> list[str]:
        if ids:
            self.ec2.terminate_instances(InstanceIds=ids)
        return ids

    def down(self, pr: int) -> list[str]:
        return self._terminate([i["InstanceId"] for i in self.live(pr)])

    def reap(self, older_than: timedelta = REAP_AFTER) -> list[str]:
        cutoff = self.now() - older_than
        return self._terminate([i["InstanceId"] for i in self.live() if i["LaunchTime"] < cutoff])

    def up(self, pr: int, sha: str, bundle: str) -> Result:
        self.down(pr)  # one preview per PR: a new push replaces the old VM
        others = {t["Value"] for i in self.live() for t in i.get("Tags", []) if t["Key"] == TAG} - {
            f"pr-{pr}"
        }
        if len(others) >= MAX_LIVE:
            raise PreviewError(
                f"{len(others)} previews are live ({', '.join(sorted(others))}); the cap is {MAX_LIVE}"
            )

        k = keys(pr, sha, self.now().strftime("%Y%m%dT%H%M%SZ"))
        self.s3.upload_file(Filename=bundle, Bucket=self.bucket, Key=k["bundle"])
        get_url = self.s3.generate_presigned_url(
            ClientMethod="get_object", Params={"Bucket": self.bucket, "Key": k["bundle"]}, ExpiresIn=URL_TTL_S
        )
        put_url = self.s3.generate_presigned_url(
            ClientMethod="put_object",
            Params={"Bucket": self.bucket, "Key": k["results"]},
            ExpiresIn=URL_TTL_S,
        )
        tags = [{"Key": TAG, "Value": f"pr-{pr}"}, {"Key": "latica:sha", "Value": sha}]
        launched = self.ec2.run_instances(
            LaunchTemplate={"LaunchTemplateName": LAUNCH_TEMPLATE, "Version": "$Default"},
            MinCount=1,
            MaxCount=1,
            UserData=user_data(get_url, put_url),
            TagSpecifications=[
                {
                    "ResourceType": "instance",
                    "Tags": [*tags, {"Key": "Name", "Value": f"factory-preview-pr-{pr}"}],
                },
                {"ResourceType": "volume", "Tags": tags},
            ],
        )["Instances"][0]
        instance, ip = launched["InstanceId"], launched.get("PrivateIpAddress", "")
        print(f"launched {instance} ({ip}) for PR {pr} at {sha[:12]}", flush=True)

        waited = 0
        while not self.s3.list_objects_v2(Bucket=self.bucket, Prefix=k["results"])["KeyCount"]:
            if waited >= self.wait_s:
                self._terminate([instance])
                return Result(False, {"status": "failed", "failed_step": "no results in time"}, instance)
            self.sleep(self.poll_s)
            waited += self.poll_s

        body = self.s3.get_object(Bucket=self.bucket, Key=k["results"])["Body"].read()
        status, files = _read_results(body)
        fence_ok = status.get("fence", {}).get("passed") is True
        if status.get("status") != "ready" or not fence_ok:
            # A broken or leaky preview never stays up (risks R1 and R6).
            self._terminate([instance])
            return Result(False, status, instance, "", files)
        ok = status.get("e2e", {}).get("exit_code") == 0
        # Failed UI tests keep the VM: the reviewer opens it to see why.
        return Result(ok, status, instance, f"http://{ip}:{NODE_PORT}", files)


def summary(result: Result, sha: str) -> str:
    """The PR comment: the URL, what was real (the fidelity line), the fence and the UI tests."""
    s = result.status
    lines = [f"### Preview of {sha[:12]}", ""]
    if result.url:
        lines.append(f"**URL (VPN):** {result.url}")
    elif s.get("status") == "ready":
        lines.append("**No preview:** the fence check found an open path; the VM was terminated.")
    else:
        lines.append(
            f"**No preview:** the bootstrap failed at *{s.get('failed_step', 'unknown')}*; the VM is gone."
        )
    if s.get("fidelity"):
        lines.append(f"**What this preview runs:** {s['fidelity']}")
    total = s.get("timings", {}).get("total")
    if total is not None:
        lines.append(f"**Time to ready:** {total / 60:.1f} min")
    fence = s.get("fence")
    if fence:
        verdict = "every attempt blocked" if fence.get("passed") else "**OPEN: the VM was terminated**"
        lines += ["", f"**Fence:** {verdict}", ""]
        lines += [f"- {c['name']}: {c['result']}" for c in fence.get("checks", [])]
    e2e = s.get("e2e")
    if e2e is not None:
        passed = e2e.get("exit_code") == 0
        lines += ["", "UI tests passed." if passed else "**UI tests failed;** the VM stays up for a look."]
    return "\n".join(lines) + "\n"


def write_files(result: Result, out: Path) -> None:
    for name, data in result.files.items():
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
