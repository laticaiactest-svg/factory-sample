#!/usr/bin/env bash
# The preview VM's bootstrap. The user data (factory/preview.py) downloads the bundle into /opt/preview and runs
# this script as root. The VM has no internet and no AWS identity, so everything comes from the bundle.
#
# Steps: install k3s offline -> k3s imports the images and applies manifests/ -> apply app/ into the
# namespace preview and wait for it -> the fence
# check -> the UI tests -> upload results.tar.gz to $RESULTS_URL (a presigned PUT URL). The upload also runs
# when a step fails, so the job always learns why.
#
# Local test: the same script runs in a Lima VM with a bundle served from the Mac (see README.md).
set -euo pipefail

cd /opt/preview
START=$(date +%s)
RESULTS=/opt/preview/results
mkdir -p "$RESULTS/e2e"
: >"$RESULTS/timings.txt"
STEP="start"
APP=$(python3 -c 'import json; print(json.load(open("meta.json"))["app"])')
PROBES=$(python3 -c 'import json; print(" ".join(json.load(open("meta.json"))["probes"]))')
export PATH="/usr/local/bin:$PATH"

step() { STEP=$1; echo "== $(date -u +%H:%M:%S) $1"; }
mark() { echo "$1 $(($(date +%s) - START))" >>"$RESULTS/timings.txt"; }
kc() { k3s kubectl "$@"; }

# wait_job <name> <seconds>: 0 when the job succeeded, 1 when it failed or ran out of time.
wait_job() {
  local name=$1 limit=$2 waited=0 s f
  while ((waited < limit)); do
    s=$(kc -n preview get job "$name" -o jsonpath='{.status.succeeded}' 2>/dev/null || true)
    f=$(kc -n preview get job "$name" -o jsonpath='{.status.failed}' 2>/dev/null || true)
    [[ "$s" == "1" ]] && return 0
    [[ -n "$f" && "$f" != "0" ]] && return 1
    sleep 3
    waited=$((waited + 3))
  done
  return 1
}

finish() {
  local rc=$?
  set +e
  local status=ready
  ((rc != 0)) && status=failed
  mark total
  kc -n preview logs "deploy/$APP" --all-containers >"$RESULTS/app.log" 2>&1
  kc -n preview logs job/e2e >"$RESULTS/e2e/output.txt" 2>&1
  kc get pods -A -o wide >"$RESULTS/pods.txt" 2>&1
  python3 - "$status" "$STEP" "$RESULTS" <<'PY'
import json, os, sys
status, step, results = sys.argv[1:4]
meta = json.load(open("meta.json"))
timings = dict((k, int(v)) for k, v in (line.split() for line in open(f"{results}/timings.txt") if line.strip()))
out = {"status": status, "app": meta["app"], "pr": meta["pr"], "sha": meta["sha"], "fidelity": meta["fidelity"],
       "k3s": meta["k3s"], "timings": timings}
if status == "failed":
    out["failed_step"] = step
fence = f"{results}/fence.json"
if os.path.exists(fence) and os.path.getsize(fence):
    out["fence"] = json.load(open(fence))
code = f"{results}/e2e/exit_code"
if os.path.exists(code):
    out["e2e"] = {"exit_code": int(open(code).read().strip())}
json.dump(out, open(f"{results}/status.json", "w"), indent=2)
PY
  cp /var/log/preview-bootstrap.log "$RESULTS/bootstrap.log" 2>/dev/null
  tar czf /opt/preview/results.tar.gz -C "$RESULTS" .
  curl -fsS --retry 5 -X PUT --upload-file /opt/preview/results.tar.gz "$RESULTS_URL" && echo "results uploaded"
}
trap finish EXIT

step "install k3s"
# Pods never reach the metadata service, which holds this VM's user data (the presigned URLs). The
# NetworkPolicy in manifests/ did not stop a TCP connection on EC2 (first preview, 2026-12-07); the raw table
# drops the packets before any k3s rule sees them. 10.42.0.0/16 is k3s's pod range.
iptables -t raw -I PREROUTING -s 10.42.0.0/16 -d 169.254.169.254/32 -j DROP
install -m 0755 k3s /usr/local/bin/k3s
ln -sf k3s /usr/local/bin/kubectl
mkdir -p /var/lib/rancher/k3s/agent/images /var/lib/rancher/k3s/server/manifests
cp images/* /var/lib/rancher/k3s/agent/images/
for f in manifests/*.yaml; do cp "$f" "/var/lib/rancher/k3s/server/manifests/preview-$(basename "$f")"; done
cat >/etc/systemd/system/k3s.service <<'UNIT'
[Unit]
Description=k3s for the factory preview
After=network-online.target
Wants=network-online.target

[Service]
Type=notify
ExecStart=/usr/local/bin/k3s server --disable=traefik --disable=servicelb --disable=metrics-server --write-kubeconfig-mode=600
KillMode=process
Delegate=yes
LimitNOFILE=1048576
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now k3s

step "k3s ready"
for _ in $(seq 60); do kc get nodes 2>/dev/null | grep -q " Ready " && break; sleep 3; done
kc get nodes | grep -q " Ready "
mark k3s_ready

step "app ready"
for _ in $(seq 60); do kc get namespace preview >/dev/null 2>&1 && break; sleep 3; done
kc apply -n preview -f app/app.yaml
kc -n preview rollout status "deploy/$APP" --timeout=420s
mark app_ready

step "fence check"
sed "s|__PROBES__|$PROBES|" jobs/fence-check.yaml | kc apply -f -
wait_job fence-check 120 || echo "the fence check found an open path (see fence.json)"
mark fence

step "UI tests"
sed "s|__APP__|$APP|" jobs/e2e.yaml | kc apply -f -
if wait_job e2e 600; then echo 0 >"$RESULTS/e2e/exit_code"; else echo 1 >"$RESULTS/e2e/exit_code"; fi
mark e2e

step "done"
