"""The program on the preview VM: it reads its inbox through a presigned URL and deploys each new generation once."""

import json

from factory.vm_agent import Agent, deploy_generation


def inbox(generation, payload="", stop=False, n=1):
    return json.dumps(
        {
            "generation": generation,
            "payload": payload,
            "results": f"https://s3/put/results-{generation}?n={n}",
            "boot": f"https://s3/put/results-0?n={n}",
            "next": f"https://s3/get/inbox?n={n}",
            "stop": stop,
        }
    ).encode()


class World:
    """Fake S3 and fake deploys: the inbox the VM reads, the uploads it makes."""

    def __init__(self, inboxes):
        self.inboxes = list(inboxes)
        self.read_urls = []
        self.puts = []
        self.deploys = []

    def fetch(self, url):
        self.read_urls.append(url)
        return self.inboxes.pop(0) if self.inboxes else None

    def put(self, url, path):
        self.puts.append((url, path))

    def deploy(self, generation, payload_url):
        self.deploys.append((generation, payload_url))
        return f"/opt/preview/gen-{generation}/results.tar.gz"


def agent(world, boot="/opt/preview/boot/results.tar.gz"):
    return Agent(
        inbox_url="https://s3/get/inbox?n=0",
        fetch=world.fetch,
        put=world.put,
        deploy=world.deploy,
        sleep=lambda s: None,
        boot_results=boot,
    )


def test_the_boot_results_go_to_generation_0_once():
    world = World([inbox(0, n=1), inbox(0, n=2)])
    a = agent(world)
    a.step()
    a.step()
    assert world.puts == [("https://s3/put/results-0?n=1", "/opt/preview/boot/results.tar.gz")]
    assert world.deploys == []


def test_each_new_generation_deploys_once_and_uploads_its_results():
    world = World(
        [inbox(0), inbox(1, "https://s3/get/payload-1"), inbox(1, "https://s3/get/payload-1"), inbox(2, "p2")]
    )
    a = agent(world)
    for _ in range(4):
        a.step()
    assert world.deploys == [(1, "https://s3/get/payload-1"), (2, "p2")]
    assert ("https://s3/put/results-1?n=1", "/opt/preview/gen-1/results.tar.gz") in world.puts


def test_the_agent_follows_the_fresh_inbox_url():
    """The poll re-signs the inbox; each copy names the URL for the next read, so the VM never holds a key."""
    world = World([inbox(0, n=7)])
    a = agent(world)
    a.step()
    a.step()
    assert world.read_urls == ["https://s3/get/inbox?n=0", "https://s3/get/inbox?n=7"]


def test_an_unreadable_inbox_keeps_the_last_url():
    world = World([inbox(0, n=3)])
    a = agent(world)
    a.step()
    assert a.step() is True  # the next read fails (an expired URL): no crash
    assert world.read_urls[-1] == "https://s3/get/inbox?n=3"


def test_stop_ends_the_loop():
    world = World([inbox(0), inbox(0, stop=True)])
    a = agent(world)
    assert a.step() is True
    assert a.step() is False


def test_a_late_vm_reports_its_boot_then_deploys():
    """The run job may queue generation 1 before the VM finished booting (FLA-5). The boot report still goes out
    first, so the run job knows the VM is up and starts its deploy wait only then."""
    world = World([inbox(1, "p1")])
    agent(world).step()
    assert world.deploys == [(1, "p1")]
    assert [u for u, _ in world.puts] == ["https://s3/put/results-0?n=1", "https://s3/put/results-1?n=1"]


def test_the_vm_limits_fit_inside_the_run_jobs_deploy_wait():
    """FLA-5: rollout 420 s + fence 120 s + UI tests 600 s outlasted the run job's 15 minutes, and the job
    terminated the VM before its results came. The VM must always answer first, with 2 minutes to spare for the
    payload download, the image import and the upload."""
    from factory import preview, vm_agent

    assert vm_agent.ROLLOUT_S + vm_agent.FENCE_S + vm_agent.E2E_S + 120 <= preview.WAIT_S


# --- one deploy ---------------------------------------------------------------------------------------------


class Shell:
    def __init__(self, fail_on=""):
        self.cmds = []
        self.fail_on = fail_on

    def __call__(self, cmd, check=True):
        self.cmds.append(cmd)
        return 1 if self.fail_on and self.fail_on in cmd else 0


def test_a_deploy_resets_the_namespace_then_applies_the_app_and_runs_the_checks(tmp_path):
    sh = Shell()
    gen = tmp_path / "gen-3"
    (gen / "images").mkdir(parents=True)
    (gen / "images" / "00.tar").write_bytes(b"x")
    (gen / "meta.json").write_text(
        json.dumps({"app": "notes-api", "fidelity": "real: Postgres", "probes": []})
    )
    status = deploy_generation(3, gen, base=tmp_path, sh=sh, wait_job=lambda name, limit: True)
    joined = "\n".join(sh.cmds)
    order = [
        "ctr -n k8s.io images import",
        "delete namespace preview",
        "apply -f",
        "apply -n preview -f",
        "wait --for=condition=Available deploy --all",
        "wait --for=condition=Complete job --all",
        "fence-check",
        "e2e",
    ]
    positions = [joined.index(step) for step in order]
    assert positions == sorted(positions)
    assert status["status"] == "ready" and status["generation"] == 3
    assert status["fidelity"] == "real: Postgres"


def test_a_deploy_that_never_gets_ready_reports_the_step(tmp_path):
    sh = Shell(fail_on="condition=Available")
    gen = tmp_path / "gen-4"
    gen.mkdir()
    (gen / "meta.json").write_text(json.dumps({"app": "notes-api", "fidelity": "", "probes": []}))
    status = deploy_generation(4, gen, base=tmp_path, sh=sh, wait_job=lambda name, limit: True)
    assert status["status"] == "failed"
    assert status["failed_step"] == "app ready"
    assert not any("e2e" in c for c in sh.cmds)


def test_a_failed_boot_reports_to_the_boot_url():
    """The run job watches results-0 while it waits for the boot; a failed boot answers there."""
    world = World([None, inbox(1, "p1")])
    assert agent(world).report_boot_only(attempts=3) is True
    assert world.puts == [("https://s3/put/results-0?n=1", "/opt/preview/boot/results.tar.gz")]
    assert world.deploys == []


def test_an_upload_sends_no_content_type_that_the_url_did_not_sign(tmp_path):
    """FLA-5: every upload from the VM got 403. urllib adds Content-Type: application/x-www-form-urlencoded to a
    request with a body, and a SigV2 presigned URL signs the Content-Type, which was empty at signing."""
    import http.server
    import threading

    from factory import vm_agent

    seen = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_PUT(self):
            seen["content_type"] = self.headers.get("Content-Type", "")
            seen["body"] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    path = tmp_path / "results.tar.gz"
    path.write_bytes(b"results")
    vm_agent._put(f"http://127.0.0.1:{server.server_port}/results-0.tar.gz?Signature=x", str(path))
    server.server_close()
    assert seen == {"content_type": "", "body": b"results"}


def test_the_ui_tests_get_the_apps_url_and_the_logs_cover_every_deployment(tmp_path):
    """Research Pulse: a router in front of five Deployments; the tests start at the router."""
    sh = Shell()
    gen = tmp_path / "gen-5"
    gen.mkdir()
    meta = {"app": "researchpulse", "url": "http://research-pulse-router", "fidelity": "", "probes": []}
    (gen / "meta.json").write_text(json.dumps(meta))
    deploy_generation(5, gen, base=tmp_path, sh=sh, wait_job=lambda name, limit: True)
    e2e = next(c for c in sh.cmds if "e2e.yaml" in c)
    assert "s|__URL__|http://research-pulse-router|" in e2e
    logs = next(c for c in sh.cmds if "app.log" in c)
    assert "get deploy -o name" in logs and "--prefix" in logs


def test_a_failed_job_of_the_app_reports_the_step(tmp_path):
    """Example: db-migrate fails; the preview says so instead of running UI tests against an empty schema."""
    sh = Shell(fail_on="condition=Complete")
    gen = tmp_path / "gen-6"
    gen.mkdir()
    (gen / "meta.json").write_text(json.dumps({"app": "researchpulse", "fidelity": "", "probes": []}))
    status = deploy_generation(6, gen, base=tmp_path, sh=sh, wait_job=lambda name, limit: True)
    assert status["failed_step"] == "app jobs"


def test_an_app_without_jobs_does_not_wait_for_any():
    """factory-preview #17: kubectl wait --all fails with "no matching resources" when the app has no Job (notes-api).
    The wait must run only when a Job exists."""
    sh = Shell()
    import tempfile
    from pathlib import Path

    gen = Path(tempfile.mkdtemp()) / "gen-7"
    gen.mkdir()
    (gen / "meta.json").write_text(json.dumps({"app": "notes-api", "fidelity": "", "probes": []}))
    deploy_generation(7, gen, base=gen.parent, sh=sh, wait_job=lambda name, limit: True)
    wait = next(c for c in sh.cmds if "condition=Complete" in c)
    assert wait.startswith("if k3s kubectl -n preview get job -o name | grep -q .; then ")
