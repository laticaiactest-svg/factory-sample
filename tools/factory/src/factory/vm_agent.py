"""The program on a preview VM (stage A): read the inbox, deploy each new generation once, upload its results.

The VM has no AWS identity. Its inbox is one S3 object that it reads through a presigned GET URL. The orchestrator
writes a new generation into the inbox for each deploy, and the poll re-signs the inbox every 2 minutes; each copy
holds the URL for the next read, so the VM always has a valid URL and never a key.

Inbox: {"generation": 2, "payload": "<GET url of payload-2.tar>", "results": "<PUT url of results-2.tar.gz>",
"boot": "<PUT url of results-0.tar.gz>", "next": "<GET url of the inbox>", "stop": false}. Results 0 are the boot:
the VM uploads them on its first read, whatever generation waits, and the run job starts its deploy wait only then.

Standard library only: bootstrap.sh runs it with the VM's own python3, from the bundle.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tarfile
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

BASE = Path("/opt/preview")
POLL_S = 5
# The VM's own limits per deploy. Together they stay 2 minutes under the run job's wait (preview.WAIT_S), so the VM
# always answers before the job gives up (FLA-5: 420 + 120 + 600 s did not fit into 15 minutes).
ROLLOUT_S = 300
FENCE_S = 120
E2E_S = 300


@dataclass
class Inbox:
    generation: int
    payload: str
    results: str
    next: str
    stop: bool = False
    boot: str = ""

    @classmethod
    def parse(cls, data: bytes) -> Inbox:
        d = json.loads(data)
        return cls(
            int(d["generation"]), d.get("payload") or "", d["results"], d["next"], bool(d.get("stop")),
            d.get("boot") or "",
        )  # fmt: skip

    def boot_url(self) -> str:
        """Where the boot results go. An inbox without `boot` (written before FLA-5's fix) uses generation 0's."""
        return self.boot or (self.results if self.generation == 0 else "")


class Agent:
    def __init__(
        self,
        inbox_url: str,
        fetch: Callable[[str], bytes | None],
        put: Callable[[str, str], None],
        deploy: Callable[[int, str], str],
        sleep: Callable[[float], None] = time.sleep,
        boot_results: str = "",
    ):
        self.url = inbox_url
        self.fetch, self.put, self.deploy, self.sleep = fetch, put, deploy, sleep
        self.boot_results = boot_results
        self.done = -1  # the last generation whose results went out; -1: not even the boot

    def step(self) -> bool:
        """One read of the inbox. False when the inbox says stop."""
        data = self.fetch(self.url)
        if data is None:
            return True  # an expired or unreachable URL: the poll writes a fresh one; keep the last
        box = Inbox.parse(data)
        self.url = box.next
        if box.stop:
            return False
        if self.done < 0:
            if self.boot_results and box.boot_url():
                self.put(box.boot_url(), self.boot_results)
            self.done = 0
        if box.generation > self.done:
            results = self.deploy(box.generation, box.payload)
            self.put(box.results, results)
            self.done = box.generation
        return True

    def run(self) -> None:
        while self.step():
            self.sleep(POLL_S)

    def report_boot_only(self, attempts: int = 60) -> bool:
        """A failed boot: send the boot results to the generation the inbox names now, then stop."""
        for _ in range(attempts):
            data = self.fetch(self.url)
            if data is not None:
                box = Inbox.parse(data)
                self.put(box.boot_url() or box.results, self.boot_results)
                return True
            self.sleep(POLL_S)
        return False


def _sh(cmd: str, check: bool = True) -> int:
    print(f"+ {time.strftime('%H:%M:%S')} {cmd}", flush=True)
    return subprocess.run(cmd, shell=True, check=False).returncode  # noqa: S602 (fixed commands, our own paths)


def _wait_job(name: str, limit: int, sh: Callable = _sh) -> bool:
    waited = 0
    while waited < limit:
        out = subprocess.run(
            ["k3s", "kubectl", "-n", "preview", "get", "job", name, "-o",
             "jsonpath={.status.succeeded}/{.status.failed}"],
            capture_output=True, text=True, check=False,
        ).stdout  # fmt: skip
        ok, _, failed = out.partition("/")
        if ok == "1":
            return True
        if failed and failed != "0":
            return False
        time.sleep(3)
        waited += 3
    return False


def deploy_generation(
    generation: int,
    gen: Path,
    base: Path = BASE,
    sh: Callable[..., int] = _sh,
    wait_job: Callable[[str, int], bool] = _wait_job,
) -> dict:
    """Reset the namespace, deploy the payload in `gen`, run the fence check and the UI tests. Returns the status."""
    meta = json.loads((gen / "meta.json").read_text())
    app = meta["app"]
    start = time.monotonic()
    timings: dict[str, int] = {}
    results = gen / "results"
    (results / "e2e").mkdir(parents=True, exist_ok=True)
    status = {
        "generation": generation,
        "status": "ready",
        "app": app,
        "pr": meta.get("pr"),
        "sha": meta.get("sha"),
        "fidelity": meta.get("fidelity", ""),
        "timings": timings,
    }

    def mark(name: str) -> None:
        timings[name] = int(time.monotonic() - start)

    def fail(step: str) -> dict:
        status["status"], status["failed_step"] = "failed", step
        mark("total")
        return status

    for image in sorted((gen / "images").glob("*.tar")) if (gen / "images").is_dir() else []:
        if sh(f"k3s ctr -n k8s.io images import {image}"):
            return fail("import images")
    # A fresh namespace on every deploy: an empty database, nothing left from the last generation.
    sh("k3s kubectl delete namespace preview --wait=true --ignore-not-found")
    if sh(f"k3s kubectl apply -f {base}/manifests/"):
        return fail("namespace and fence")
    if sh(f"k3s kubectl apply -n preview -f {gen}/app.yaml"):
        return fail("apply app")
    # Every Deployment of the app, then every Job (migrations, seeds): an app may have several of each.
    if sh(f"k3s kubectl -n preview wait --for=condition=Available deploy --all --timeout={ROLLOUT_S}s"):
        return fail("app ready")
    # `wait --all` fails with "no matching resources" when there is no Job (factory-preview #17, notes-api).
    jobs_done = f"k3s kubectl -n preview wait --for=condition=Complete job --all --timeout={ROLLOUT_S}s"
    if sh(f"if k3s kubectl -n preview get job -o name | grep -q .; then {jobs_done}; fi"):
        return fail("app jobs")
    mark("app_ready")

    probes = " ".join(meta.get("probes", []))
    jobs = base / "jobs"
    fence = f"sed -e 's|__PROBES__|{probes}|' -e 's|__WORK__|{gen}|' {jobs}/fence-check.yaml"
    sh(f"{fence} | k3s kubectl apply -f -")
    wait_job("fence-check", FENCE_S)
    fence_file = results / "fence.json"
    if fence_file.exists() and fence_file.stat().st_size:
        status["fence"] = json.loads(fence_file.read_text())
    mark("fence")

    url = meta.get("url") or f"http://{app}:8000"
    sh(f"sed -e 's|__URL__|{url}|' -e 's|__WORK__|{gen}|' {jobs}/e2e.yaml | k3s kubectl apply -f -")
    status["e2e"] = {"exit_code": 0 if wait_job("e2e", E2E_S) else 1}
    sh(f"k3s kubectl -n preview logs job/e2e > {results}/e2e/output.txt 2>&1", check=False)
    logs = "xargs -I{} k3s kubectl -n preview logs {} --all-containers --prefix"
    sh(f"k3s kubectl -n preview get deploy -o name | {logs} > {results}/app.log 2>&1", check=False)
    mark("total")
    return status


def _fetch(url: str) -> bytes | None:
    try:
        with urllib.request.urlopen(url, timeout=20) as r:  # noqa: S310 (presigned https URLs)
            return r.read()
    except OSError as e:
        print(f"inbox read failed: {e}", flush=True)
        return None


def _put(url: str, path: str) -> None:
    data = Path(path).read_bytes()
    # An empty Content-Type: urllib would send application/x-www-form-urlencoded, and a SigV2 presigned URL signs the
    # Content-Type it was made with (none), so S3 answers 403 (FLA-5).
    req = urllib.request.Request(url, data=data, method="PUT", headers={"Content-Type": ""})  # noqa: S310
    for attempt in range(5):
        try:
            urllib.request.urlopen(req, timeout=120).close()  # noqa: S310
            return
        except OSError as e:
            print(f"upload failed ({attempt + 1}/5): {e}", flush=True)
            time.sleep(5)


def _deploy(generation: int, payload_url: str) -> str:
    gen = BASE / f"gen-{generation}"
    shutil.rmtree(gen, ignore_errors=True)
    gen.mkdir(parents=True)
    data = _fetch(payload_url)
    if data is None:
        status = {
            "generation": generation,
            "status": "failed",
            "failed_step": "download payload",
            "timings": {},
        }
    else:
        tar_path = gen / "payload.tar"
        tar_path.write_bytes(data)
        with tarfile.open(tar_path) as tar:
            tar.extractall(gen, filter="data")
        tar_path.unlink()
        status = deploy_generation(generation, gen)
    results = gen / "results"
    results.mkdir(exist_ok=True)
    (results / "status.json").write_text(json.dumps(status, indent=2))
    out = gen / "results.tar.gz"
    with tarfile.open(out, "w:gz") as tar:
        tar.add(results, arcname=".")
    return str(out)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--inbox", required=True)
    p.add_argument("--boot-results", default="")
    p.add_argument("--boot-only", action="store_true", help="The boot failed: report it and stop")
    args = p.parse_args()
    agent = Agent(args.inbox, _fetch, _put, _deploy, boot_results=args.boot_results)
    if args.boot_only:
        agent.report_boot_only()
        return
    agent.run()
    print("inbox says stop: shutting down", flush=True)
    _sh("shutdown -h now")  # the launch template terminates the VM on shutdown


if __name__ == "__main__":
    main()
