#!/usr/bin/env bash
# The preview VM's boot (stage A). The user data (factory/preview.py) downloads the base bundle into /opt/preview and
# runs this script as root, with INBOX_URL set. The VM has no internet and no AWS identity, so everything comes from
# the base bundle: k3s, the base images (Postgres, the S3 stand-in, the test image), the fence and the jobs.
#
# Steps: install k3s offline -> k3s imports the base images and applies manifests/ (namespace, fence) -> wait until
# the node is Ready -> hand over to vm_agent.py, which reports the boot as generation 0 and then deploys each
# generation that the inbox names (the app arrives later, in a payload).
#
# Local test: the same script runs in a Lima VM with a bundle served from the Mac (see README.md).
set -euo pipefail

cd /opt/preview
START=$(date +%s)
BOOT=/opt/preview/boot
mkdir -p "$BOOT/results"
STATUS=failed
STEP=start
export PATH="/usr/local/bin:$PATH"

step() { STEP=$1; echo "== $(date -u +%H:%M:%S) $1"; }

report_boot() {
  python3 - "$STATUS" "$STEP" "$(($(date +%s) - START))" "$BOOT" <<'PY'
import json, sys
status, step, seconds, boot = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
meta = json.load(open("meta.json"))
out = {"generation": 0, "status": status, "app": meta["app"], "k3s": meta["k3s"], "timings": {"boot": seconds}}
if status == "failed":
    out["failed_step"] = step
json.dump(out, open(f"{boot}/results/status.json", "w"), indent=2)
PY
  cp /var/log/preview-bootstrap.log "$BOOT/results/bootstrap.log" 2>/dev/null || true
  tar czf "$BOOT/results.tar.gz" -C "$BOOT/results" .
}

on_exit() {
  # Only a failed boot ends here; a good boot execs vm_agent.py. Report generation 0 as failed, then stop.
  report_boot
  python3 /opt/preview/vm_agent.py --inbox "$INBOX_URL" --boot-results "$BOOT/results.tar.gz" --boot-only || true
}
trap on_exit EXIT

step "install k3s"
# Pods never reach the metadata service, which holds this VM's user data (the presigned URLs). The NetworkPolicy
# in manifests/ did not stop a TCP connection on EC2 (first preview, 2026-12-07); the raw table drops the packets
# before any k3s rule sees them. 10.42.0.0/16 is k3s's pod range.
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
for _ in $(seq 100); do k3s kubectl get nodes 2>/dev/null | grep -q " Ready " && break; sleep 3; done
k3s kubectl get nodes | grep -q " Ready "
for _ in $(seq 60); do k3s kubectl get namespace preview >/dev/null 2>&1 && break; sleep 3; done

STATUS=ready
step "agent"
report_boot
trap - EXIT
exec python3 /opt/preview/vm_agent.py --inbox "$INBOX_URL" --boot-results "$BOOT/results.tar.gz"
