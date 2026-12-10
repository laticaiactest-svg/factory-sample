"""factory preview: one k3s VM per ticket (or per PR), started early and redeployed in place (stage A).

factory-run calls `start` when the agent starts: the agent builds the base bundle from main, puts it in the preview
bucket, and launches one VM from the launch template `latica-factory-preview`. The VM boots while the agent codes.
When the PR is ready, `deploy` uploads a payload (the app image, the chart, the UI tests) as the next generation and
writes the VM's inbox. The VM reads the inbox through a presigned URL, resets its namespace, deploys, runs the fence
check and the UI tests, and uploads that generation's results. A rework round deploys into the same VM.

The VM has no instance profile and no route to the agents. Presigned URLs end with the signer's session (a few
hours), so the poll calls `refresh` every 2 minutes: it re-signs every live VM's inbox, and each inbox holds the URL
for the next read.

S3 layout: previews/<key>/<run>/{desired.json, inbox.json, payload-<g>.tar, results-<g>.tar.gz}, and the shared base
cache previews/bases/<base key>/{base.tar, base.json}.
Example: key ticket-fla-4, run 20261207T221500Z (the launch time), generation 2 after one rework round.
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
TAG = "latica:factory-preview"  # the VM key: ticket-fla-4 or pr-11
RUN_TAG = "latica:preview-run"  # the launch time: the S3 folder of this VM
MAX_LIVE = 3  # previews at once; the prototype's cap
URL_TTL_S = 6 * 3600  # asked for; S3 ends a URL earlier when the signer's session ends
WAIT_S = 15 * 60  # risk R6: a deploy that has no results in 15 minutes fails; the clock starts after the boot
BOOT_WAIT_S = 12 * 60  # a VM that has not booted 12 minutes after a deploy was queued fails
POLL_S = 10
FIND_S = 60  # EC2's search lags a launch by seconds; a VM missing for a minute is really missing
REAP_AFTER = timedelta(days=7)
NODE_PORT = 30080
LIVE_STATES = ["pending", "running", "stopping", "stopped"]


class PreviewError(Exception):
    pass


def vm_key(ticket: str | None = None, pr: int | None = None) -> str:
    return f"ticket-{ticket.lower()}" if ticket else f"pr-{pr}"


def paths(key: str, run: str) -> dict:
    prefix = f"previews/{key}/{run}/"
    return {
        "prefix": prefix,
        "desired": prefix + "desired.json",
        "inbox": prefix + "inbox.json",
        "payload": lambda g: f"{prefix}payload-{g}.tar",
        "results": lambda g: f"{prefix}results-{g}.tar.gz",
    }


def user_data(base_url: str, inbox_url: str) -> str:
    """The VM's whole start script. It stays tiny: the real work is bootstrap.sh in the base bundle."""
    return (
        "#!/bin/bash\n"
        "# factory preview: download the base bundle, boot, then follow the inbox. No AWS identity on this VM.\n"
        "set -euo pipefail\n"
        "# The log also goes to the serial console: `aws ec2 get-console-output` is the only window into this VM.\n"
        "exec > >(tee -a /var/log/preview-bootstrap.log >/dev/console) 2>&1\n"
        "mkdir -p /opt/preview && cd /opt/preview\n"
        f"curl -fsS --retry 5 -o base.tar {shlex.quote(base_url)}\n"
        "tar xf base.tar && rm base.tar\n"
        f"export INBOX_URL={shlex.quote(inbox_url)}\n"
        "exec bash ./bootstrap.sh\n"
    )


@dataclass
class Vm:
    instance_id: str
    ip: str
    run: str


@dataclass
class Result:
    ok: bool
    status: dict
    instance_id: str = ""
    url: str = ""
    files: dict[str, bytes] = field(default_factory=dict)
    terminated: bool = False  # the preview terminated the VM; otherwise it stays for the next deploy


def _read_results(data: bytes) -> tuple[dict, dict[str, bytes]]:
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar.getmembers():
            if member.isfile():
                files[member.name.removeprefix("./")] = tar.extractfile(member).read()
    return json.loads(files.get("status.json", b"{}") or b"{}"), files


def base_paths(base_key: str) -> dict:
    """The shared base cache: one base bundle per key (preview_bundle.base_key), for every VM that boots from it.
    base.json is written after base.tar, so a base.json means a complete base."""
    prefix = f"previews/bases/{base_key}/"
    return {"tar": prefix + "base.tar", "meta": prefix + "base.json"}


def _tag(instance: dict, key: str) -> str:
    return next((t["Value"] for t in instance.get("Tags", []) if t["Key"] == key), "")


@dataclass
class Preview:
    ec2: object
    s3: object
    bucket: str
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    sleep: Callable[[float], None] = time.sleep
    wait_s: int = WAIT_S
    boot_wait_s: int = BOOT_WAIT_S
    poll_s: int = POLL_S

    # --- EC2 ---------------------------------------------------------------------------------------------------

    def live(self, key: str | None = None) -> list[dict]:
        filters = [
            {"Name": f"tag:{TAG}", "Values": [key or "*"]},
            {"Name": "instance-state-name", "Values": LIVE_STATES},
        ]
        found = self.ec2.describe_instances(Filters=filters)
        return [i for r in found["Reservations"] for i in r["Instances"]]

    def live_keys(self) -> set[str]:
        return {_tag(i, TAG) for i in self.live()}

    def _terminate(self, ids: list[str]) -> list[str]:
        if ids:
            self.ec2.terminate_instances(InstanceIds=ids)
        return ids

    def down(self, key: str) -> list[str]:
        return self._terminate([i["InstanceId"] for i in self.live(key)])

    def reap(self, older_than: timedelta = REAP_AFTER) -> list[str]:
        cutoff = self.now() - older_than
        return self._terminate([i["InstanceId"] for i in self.live() if i["LaunchTime"] < cutoff])

    # --- S3 ----------------------------------------------------------------------------------------------------

    def _url(self, method: str, key: str) -> str:
        return self.s3.generate_presigned_url(
            ClientMethod=method, Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=URL_TTL_S
        )

    def _read_json(self, key: str) -> dict:
        return json.loads(self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read())

    def _write_json(self, key: str, value: dict) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=json.dumps(value, indent=2).encode())

    def _write_inbox(self, key: str, run: str, desired: dict) -> None:
        p, g = paths(key, run), desired["generation"]
        inbox = {
            "generation": g,
            "payload": self._url("get_object", p["payload"](g)) if g else "",
            "results": self._url("put_object", p["results"](g)),
            "boot": self._url("put_object", p["results"](0)),
            "next": self._url("get_object", p["inbox"]),
            "stop": False,
        }
        self._write_json(p["inbox"], inbox)

    # --- the lifecycle -----------------------------------------------------------------------------------------

    def ensure_room(self, key: str) -> None:
        others = self.live_keys() - {key}
        if len(others) >= MAX_LIVE:
            raise PreviewError(
                f"{len(others)} previews are live ({', '.join(sorted(others))}); the cap is {MAX_LIVE}"
            )

    def cached_base(self, base_key: str) -> dict | None:
        """The meta of the cached base with this key, or None when the cache has none."""
        meta = base_paths(base_key)["meta"]
        return self._read_json(meta) if self._exists(meta) else None

    def store_base(self, base_key: str, path: str, meta: dict) -> None:
        b = base_paths(base_key)
        self.s3.upload_file(Filename=path, Bucket=self.bucket, Key=b["tar"])
        self._write_json(b["meta"], meta)

    def start(self, key: str, base_key: str, base_images: list[str], instance_type: str = "") -> Vm:
        """Launch the VM for `key`, or return the one that runs. The VM boots from the cached base `base_key`.

        `instance_type` (preview.toml) overrides the launch template's size. Example: m6i.xlarge for Research Pulse.
        """
        running = self.live(key)
        if running:
            i = running[0]
            return Vm(i["InstanceId"], i.get("PrivateIpAddress", ""), _tag(i, RUN_TAG))
        self.ensure_room(key)
        run = self.now().strftime("%Y%m%dT%H%M%SZ")
        p = paths(key, run)
        desired = {"generation": 0, "base": base_key, "base_images": base_images}
        self._write_json(p["desired"], desired)
        self._write_inbox(key, run, desired)
        tags = [{"Key": TAG, "Value": key}, {"Key": RUN_TAG, "Value": run}]
        size = {"InstanceType": instance_type} if instance_type else {}
        launched = self.ec2.run_instances(
            **size,
            LaunchTemplate={"LaunchTemplateName": LAUNCH_TEMPLATE, "Version": "$Default"},
            MinCount=1,
            MaxCount=1,
            UserData=user_data(
                self._url("get_object", base_paths(base_key)["tar"]), self._url("get_object", p["inbox"])
            ),
            TagSpecifications=[
                {
                    "ResourceType": "instance",
                    "Tags": [*tags, {"Key": "Name", "Value": f"factory-preview-{key}"}],
                },
                {"ResourceType": "volume", "Tags": tags},
            ],
        )["Instances"][0]
        print(
            f"launched {launched['InstanceId']} ({launched.get('PrivateIpAddress', '')}) for {key}",
            flush=True,
        )
        return Vm(launched["InstanceId"], launched.get("PrivateIpAddress", ""), run)

    def _vm(self, key: str) -> dict:
        waited = 0
        while not (running := self.live(key)):
            if waited >= FIND_S:
                raise PreviewError(f"no preview VM for {key}; run `factory preview start` first")
            self.sleep(self.poll_s)
            waited += self.poll_s
        return running[0]

    def base_images(self, key: str) -> list[str]:
        return self._read_json(paths(key, _tag(self._vm(key), RUN_TAG))["desired"]).get("base_images", [])

    def deploy(self, key: str, payload: str) -> Result:
        """Send `payload` as the next generation and wait for its results."""
        vm = self._vm(key)
        instance, run, ip = vm["InstanceId"], _tag(vm, RUN_TAG), vm.get("PrivateIpAddress", "")
        p = paths(key, run)
        desired = self._read_json(p["desired"])
        desired["generation"] = g = desired["generation"] + 1
        self.s3.upload_file(Filename=payload, Bucket=self.bucket, Key=p["payload"](g))
        self._write_json(p["desired"], desired)
        self._write_inbox(key, run, desired)
        print(f"deploying generation {g} to {instance} ({ip})", flush=True)

        booted = self._wait_for_boot(p)
        if booted is not None:
            self._terminate([instance])
            return Result(False, booted, instance, terminated=True)

        waited = 0
        while not self._exists(p["results"](g)):
            if waited >= self.wait_s:
                self._terminate([instance])
                return Result(
                    False,
                    {"status": "failed", "failed_step": "no results in time"},
                    instance,
                    terminated=True,
                )
            self.sleep(self.poll_s)
            waited += self.poll_s

        status, files = _read_results(
            self.s3.get_object(Bucket=self.bucket, Key=p["results"](g))["Body"].read()
        )
        if status.get("generation") == 0:
            # The boot failed and answered this generation: the VM is useless.
            status["failed_step"] = f"boot: {status.get('failed_step', 'unknown')}"
            self._terminate([instance])
            return Result(False, status, instance, "", files, terminated=True)
        if status.get("status") == "ready" and status.get("fence", {}).get("passed") is not True:
            self._terminate([instance])  # a leaky preview never stays up (risk R1)
            return Result(False, status, instance, "", files, terminated=True)
        url = f"http://{ip}:{NODE_PORT}" if status.get("status") == "ready" else ""
        ok = status.get("status") == "ready" and status.get("e2e", {}).get("exit_code") == 0
        # A failed deploy or failed UI tests keep the VM: the next push deploys into it again.
        return Result(ok, status, instance, url, files)

    def _exists(self, key: str) -> bool:
        return bool(self.s3.list_objects_v2(Bucket=self.bucket, Prefix=key)["KeyCount"])

    def _wait_for_boot(self, p: dict) -> dict | None:
        """Wait for the boot results (results 0). None when the VM booted; otherwise the failed status."""
        waited = 0
        while not self._exists(p["results"](0)):
            if waited >= self.boot_wait_s:
                return {"status": "failed", "failed_step": "no boot in time"}
            self.sleep(self.poll_s)
            waited += self.poll_s
        status, _ = _read_results(self.s3.get_object(Bucket=self.bucket, Key=p["results"](0))["Body"].read())
        if status.get("status") == "ready":
            return None
        return status | {"failed_step": f"boot: {status.get('failed_step', 'unknown')}"}

    def refresh(self) -> list[str]:
        """Re-sign the inbox of every live VM, so its URLs never expire. The poll runs this every 2 minutes."""
        done = []
        for i in self.live():
            key, run = _tag(i, TAG), _tag(i, RUN_TAG)
            if not run:
                continue
            p = paths(key, run)
            if not self.s3.list_objects_v2(Bucket=self.bucket, Prefix=p["desired"])["KeyCount"]:
                continue
            self._write_inbox(key, run, self._read_json(p["desired"]))
            done.append(key)
        return done


def summary(result: Result, sha: str) -> str:
    """The PR comment: the URL, what was real (the fidelity line), the fence and the UI tests."""
    s = result.status
    lines = [f"### Preview of {sha[:12]}", ""]
    if result.url:
        lines.append(f"**URL (VPN):** {result.url}")
    elif s.get("status") == "ready":
        lines.append("**No preview:** the fence check found an open path; the VM was terminated.")
    else:
        where = "the VM is gone." if result.terminated else "the VM stays up for the next deploy."
        if not result.instance_id:
            where = ""
        lines.append(
            f"**No preview:** the preview failed at *{s.get('failed_step', 'unknown')}*. {where}".rstrip()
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
