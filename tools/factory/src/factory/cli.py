"""The commands Jenkins runs.

factory poll --starts starts.json             (job factory-poll; LINEAR_API_KEY, GH_TOKEN)
factory run --ticket FLA-1 --mode new          (job factory-run; + CLAUDE_CODE_OAUTH_TOKEN)
factory comment --pr 11 --body-file x.md       (post a text file as a PR comment)
factory preview start --ticket FLA-4 --repo factory                          (factory-run, while the agent codes)
factory preview deploy --ticket FLA-4 --pr 15 --repo work/repo --comment     (factory-run, when the PR is ready)
factory preview up --pr 11 --sha <SHA> --repo work/repo --comment            (factory-preview: start + deploy)
factory preview down --ticket FLA-4 | reap | refresh                         (PREVIEW_BUCKET on every preview call)
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from factory import config
from factory.agent import AgentResult, docker_command, parse_result, stream_lines, tests_command
from factory.poll import Action, PrView, Ticket, is_stuck, plan
from factory.progress import watch_file
from factory.state import PrState, render_state


def free_slots(tickets: list[Ticket], pool: int = config.POOL_SIZE, now: datetime | None = None) -> int:
    running = sum(1 for t in tickets if "factory-running" in t.labels and not is_stuck(t, now))
    return max(0, pool - running)


def day_usage(states: list[PrState], day: str) -> tuple[int, float]:
    return sum(s.runs_on(day) for s in states), round(sum(s.cost_on(day) for s in states), 4)


def apply_actions(
    actions: list[Action],
    linear,
    github,
    starts_file: Path,
    prs: dict[int, PrView],
    dry_run: bool = False,
    preview_down=None,
) -> None:
    starts = []
    if dry_run:
        print("DRY RUN: the plan below changes nothing and starts nothing.")
    for a in actions:
        print(f"{a.kind:8} {a.ticket} {a.reason} {sorted(a.add)} {sorted(a.remove)} {a.text[:60]!r}")
        if dry_run:
            continue
        if a.kind == "label":
            linear.relabel(a.ticket_id, a.add, a.remove)
        elif a.kind == "comment":
            linear.comment(a.ticket_id, a.text)
        elif a.kind == "handover":
            view = prs[a.pr]
            view.state_comment.handed_over = True
            if view.state_comment_id:
                github.edit_comment(view.state_comment_id, render_state(view.state_comment))
            linear.comment(a.ticket_id, a.text)
        elif a.kind == "start":
            starts.append(a.params)
        elif a.kind == "preview_down":
            print(f"terminated {preview_down(a.params['KEY'])} ({a.params['KEY']})")
    starts_file.write_text(json.dumps(starts))


def cmd_poll(args) -> int:
    from factory.github import GitHub
    from factory.linear import Linear

    linear, github = Linear(), GitHub()
    tickets = linear.tickets()
    writers = github.writers()
    prs = {p["number"]: github.view(p, writers) for p in github.factory_prs()}
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    runs, cost = day_usage([v.state_comment for v in prs.values()], today)
    print(f"tickets={len(tickets)} prs={len(prs)} runs_today={runs} cost_today=${cost:.2f}")
    now = datetime.now(UTC)
    previews = _previews_or_none()
    actions = plan(
        tickets,
        list(prs.values()),
        free_slots(tickets, now=now),
        runs_today=runs,
        cost_today=cost,
        now=now,
        live_previews=previews.live_keys() if previews else frozenset(),
    )
    apply_actions(
        actions,
        linear,
        github,
        Path(args.starts),
        prs,
        dry_run=args.dry_run,
        preview_down=previews.down if previews else (lambda key: []),
    )
    if previews and not args.dry_run:
        print(f"reaped: {previews.reap()}")
        print(f"inboxes re-signed: {previews.refresh()}")
    return 0


def _previews_or_none():
    """The poll's preview client, or None outside the dev controller (no PREVIEW_BUCKET)."""
    return _previews() if os.environ.get("PREVIEW_BUCKET") else None


def docker_agent(image: str, model: str, linear, ticket_key: str, timeout_s: int):
    """Run the agent container; a watchdog kills it on `factory-stop` or at the timeout."""

    def run_agent(work: Path, prompt: str, progress=None) -> AgentResult:
        name = f"factory-{ticket_key.lower()}-{int(time.time())}"
        progress_dir = work.parent / f"{work.name}-progress"  # outside the work tree: never committed
        shutil.rmtree(progress_dir, ignore_errors=True)
        progress_dir.mkdir(parents=True)
        cmd = docker_command(
            image=image,
            work=str(work),
            budget_usd=config.RUN_BUDGET_USD,
            model=model,
            name=name,
            progress_dir=str(progress_dir),
        )
        stop = threading.Event()

        def watchdog():
            started = time.time()
            while not stop.wait(30):
                why = "timeout" if time.time() - started > timeout_s else None
                if not why and "factory-stop" in linear.ticket(ticket_key).labels:
                    why = "factory-stop"
                if why:
                    print(f"watchdog: {why}, killing {name}", flush=True)
                    subprocess.run(["docker", "kill", name], check=False)
                    return

        threading.Thread(target=watchdog, daemon=True).start()
        watcher = None
        if progress is not None:
            watcher = threading.Thread(
                target=watch_file,
                args=(progress_dir / "checklist.md", progress.on_checklist, stop),
                daemon=True,
            )
            watcher.start()
        stdout, rc = stream_lines(cmd, prompt, progress.on_event if progress else (lambda line: None))
        stop.set()
        if watcher:
            watcher.join(timeout=5)
        # The full event stream is the run's audit trail (archived by Jenkins as agent-output.json).
        Path(os.environ.get("WORKSPACE", ".")).joinpath("agent-output.json").write_text(stdout)
        try:
            return parse_result(stdout)
        except ValueError as e:
            return AgentResult(status="failed", summary=f"{e} (exit {rc})")

    return run_agent


def container_tests(image: str):
    """The gate's test run, in the agent image with no keys (see agent.tests_command)."""

    def run_tests(work: Path, coverage_json: Path) -> bool:
        name = ".factory-coverage.json"  # the container can write only inside the work tree
        proc = subprocess.run(tests_command(image, str(work), name), capture_output=True, text=True)
        print(proc.stdout[-3000:])
        inside = work / name
        if inside.exists():
            inside.replace(coverage_json)
        return proc.returncode == 0

    return run_tests


def cmd_run(args) -> int:
    from factory.github import GitHub
    from factory.linear import Linear
    from factory.run import Deps, run

    linear = Linear()
    deps = Deps(
        linear=linear,
        github=GitHub(),
        run_agent=docker_agent(args.image, args.model, linear, args.ticket, args.timeout),
        run_tests=container_tests(args.image),
        clone_url=f"https://github.com/{config.REPO}.git",
        push_token=os.environ["GH_TOKEN"],
        workdir=Path(args.workdir),
        build_url=os.environ.get("BUILD_URL", "local"),
        now=lambda: datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    outcome = run(args.ticket, args.mode, int(args.pr) if args.pr else None, deps)
    print(json.dumps(outcome.__dict__))
    Path(args.outcome).write_text(json.dumps(outcome.__dict__))
    return 0 if outcome.status in ("pr_open", "pr_updated", "needs_info", "declined", "stopped") else 1


def cmd_comment(args) -> int:
    from factory.github import GitHub

    GitHub().comment(int(args.pr), Path(args.body_file).read_text())
    return 0


def _previews():
    import boto3

    from factory.preview import Preview

    region = os.environ.get("AWS_REGION", "us-east-1")
    return Preview(
        ec2=boto3.client("ec2", region_name=region),
        s3=boto3.client("s3", region_name=region),
        bucket=os.environ["PREVIEW_BUCKET"],
    )


def _spec(args, out: Path):
    from factory.preview_bundle import BundleSpec

    return BundleSpec(
        repo=Path(args.repo),
        app=args.app,
        out=out,
        pr=int(args.pr or 0),
        sha=args.sha,
        arch=args.arch,
        mirror=args.mirror,
        probes=tuple(args.probe),
    )


def cmd_preview(args) -> int:
    from factory import preview, preview_app, preview_bundle

    previews = _previews()
    key = preview.vm_key(ticket=args.ticket or None, pr=int(args.pr) if args.pr else None)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    if args.action == "down":
        print(f"terminated: {previews.down(key)}")
        return 0
    if args.action == "reap":
        print(f"terminated: {previews.reap()}")
        return 0
    if args.action == "refresh":
        print(f"re-signed: {previews.refresh()}")
        return 0
    try:
        if args.action in ("start", "up") and not previews.live(key):
            previews.ensure_room(key)  # before a 1.5 GB build that would be wasted
            spec = _spec(args, out / "base.tar")
            base_key = preview_bundle.base_key(spec)
            meta = previews.cached_base(base_key)
            if meta is None:
                meta = preview_bundle.build_base(spec)
                previews.store_base(base_key, str(spec.out), meta)
                print(f"built the base {base_key} and cached it", flush=True)
            else:
                print(f"the base {base_key} comes from the cache", flush=True)
            size = preview_app.load(spec.repo, spec.app).instance_type
            vm = previews.start(key, base_key, meta["base_images"], instance_type=size)
            print(f"preview VM {vm.instance_id} ({vm.ip}) for {key}, run {vm.run}")
        if args.action == "start":
            return 0
        preview_bundle.build_payload(_spec(args, out / "payload.tar"), previews.base_images(key))
        result = previews.deploy(key, str(out / "payload.tar"))
    except preview.PreviewError as e:
        result = preview.Result(False, {"status": "failed", "failed_step": str(e)})
        if args.action == "start":
            print(f"no preview VM: {e}")
            return 1
    preview.write_files(result, out)
    text = preview.summary(result, args.sha)
    (out / "summary.md").write_text(text)
    (out / "result.json").write_text(
        json.dumps({"ok": result.ok, "url": result.url, "instance": result.instance_id})
    )
    print(text)
    if args.comment and args.pr:
        from factory.github import GitHub

        GitHub().comment(int(args.pr), text)
    return 0 if result.ok else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="factory")
    sub = p.add_subparsers(dest="cmd", required=True)
    poll = sub.add_parser("poll")
    poll.add_argument("--starts", default="starts.json")
    poll.add_argument("--dry-run", action="store_true", help="Read and print the plan; change nothing")
    r = sub.add_parser("run")
    r.add_argument("--ticket", required=True)
    r.add_argument("--mode", choices=["new", "rework"], required=True)
    r.add_argument("--pr", default="")
    r.add_argument("--image", default="factory-agent:local")
    r.add_argument("--model", default="sonnet")
    r.add_argument("--workdir", default="work/repo")
    r.add_argument("--outcome", default="outcome.json")
    r.add_argument("--timeout", type=int, default=50 * 60)
    c = sub.add_parser("comment")
    c.add_argument("--pr", required=True)
    c.add_argument("--body-file", required=True)
    pv = sub.add_parser("preview")
    pv.add_argument("action", choices=["start", "deploy", "up", "down", "reap", "refresh"])
    pv.add_argument("--ticket", default="", help="The VM key for factory runs: ticket-fla-4")
    pv.add_argument("--pr", default="", help="The PR to comment on; the VM key when there is no ticket")
    pv.add_argument("--sha", default="")
    pv.add_argument("--repo", default="work/repo")
    pv.add_argument("--app", default="notes-api")
    pv.add_argument("--arch", default="amd64", choices=["amd64", "arm64"])
    pv.add_argument(
        "--mirror", default="", help="Prefix for Docker official images, e.g. <ECR>/ecr-public/docker/library"
    )
    pv.add_argument("--probe", action="append", default=[], help="host:port the fence check must not reach")
    pv.add_argument("--out", default="preview")
    pv.add_argument("--comment", action="store_true", help="Post the summary on the PR")
    args = p.parse_args(argv)
    return {"poll": cmd_poll, "run": cmd_run, "comment": cmd_comment, "preview": cmd_preview}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
