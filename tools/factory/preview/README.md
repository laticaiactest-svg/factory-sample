# The factory preview: one k3s VM per ticket, redeployed in place

`factory-run` gives every factory ticket its own preview VM. The VM starts when the agent starts, so it is ready
when the PR is. The VM runs the PR's app with the services that `apps/<app>/chart/values-preview.yaml` names.
Example: for `notes-api`, the VM runs a real Postgres 17 and versitygw as the S3 stand-in.

## How the pieces talk

The preview VM sits in the app tier of the dev platform VPC (`10.40.0.0/16`). The Jenkins agents sit in the old dev
VPC (`172.23.0.0/20`), and no route joins the two VPCs. So the agent and the VM never talk directly. They exchange
objects in the preview bucket, under `previews/<key>/<run>/`. The key names the ticket (`ticket-fla-4`), or the PR
for a manual preview (`pr-11`); the run is the launch time.

1. When the agent starts, `factory preview start` takes the base bundle (k3s, the base images, the fence,
   `vm_agent.py`) from the cache `previews/bases/<base key>/`, or builds it from main and caches it. Then
   `start` launches the VM from the launch template `latica-factory-preview`. The base key hashes everything in the
   base and the ISO week. Example: two tickets in the same week share one base; a change to `vm_agent.py` or a new
   week builds a new one. The bucket expires every object after 7 days, old bases too.
2. The VM boots k3s while the agent codes, then reads its inbox (`inbox.json`) through a presigned URL.
3. When the PR is ready, `factory preview deploy` builds a payload from the PR's commit (the app image, the rendered
   chart, the UI tests) and writes it into the inbox as the next generation.
4. The VM resets the namespace (an empty database), deploys the payload, runs the fence check and the UI tests, and
   uploads `results-<g>.tar.gz` through a presigned URL.
5. `deploy` reads the results and posts the summary on the PR. A rework round deploys into the same VM.
6. The poll re-signs every live VM's inbox every 2 minutes (presigned URLs end with the signer's session), and
   terminates the VM when the PR closes, or after 7 days.

The VM has no instance profile. Its security group allows outbound HTTPS only to the S3 prefix list, so the VM
reaches neither the internet nor Jenkins nor EKS. The fence check proves this on every deploy.

| File | What it does |
|---|---|
| `bootstrap.sh` | Runs on the VM as root: k3s, the base images, the fence; then hands over to `vm_agent.py` |
| `../src/factory/vm_agent.py` | Runs on the VM: reads the inbox, deploys each new generation, uploads its results |
| `k3s.lock` | The k3s version and its checksums for both architectures |
| `manifests/` | Applied at boot and after each reset: the namespace `preview` and the fence (copied from laticcino) |
| `jobs/` | The fence check and the UI tests, as Kubernetes Jobs, per generation |
| `e2e/Dockerfile` | The test image: Playwright, pytest, and Python for the fence check |

## Test the VM side locally

A developer runs the whole VM side on a Mac with Lima. A small HTTP server plays S3: it serves GET from a folder and
writes PUT bodies into it. The developer edits `inbox.json` in that folder by hand.

```bash
uv run --all-packages python -c "
from pathlib import Path
from factory.preview_bundle import BundleSpec, build_base, build_payload
w = Path('<WORK_DIR>')
m = build_base(BundleSpec(repo=Path('.'), app='notes-api', out=w / 'base.tar', arch='arm64'))
build_payload(BundleSpec(repo=Path('.'), app='notes-api', out=w / 'payload-1.tar', arch='arm64'), m['base_images'])"
python3 <STUB_SERVER> <WORK_DIR> &
limactl create --name=preview-test --cpus=4 --memory=6 --mount-none template://ubuntu-24.04
limactl start preview-test
```

Then the developer writes `inbox.json` with generation 0, runs the user data in the VM, and raises the generation:

```bash
H=http://host.lima.internal:8765
echo '{"generation": 0, "payload": "", "results": "'$H'/results-0.tar.gz", "next": "'$H'/inbox.json"}' > <WORK_DIR>/inbox.json
uv run --all-packages python -c "from factory.preview import user_data; print(user_data('$H/base.tar', '$H/inbox.json'))" > userdata.sh
limactl copy userdata.sh preview-test:/tmp/userdata.sh
limactl shell preview-test sudo bash /tmp/userdata.sh &
echo '{"generation": 1, "payload": "'$H'/payload-1.tar", "results": "'$H'/results-1.tar.gz", "next": "'$H'/inbox.json"}' > <WORK_DIR>/inbox.json
```

| Placeholder | What it means | Example |
|---|---|---|
| `<WORK_DIR>` | A folder outside the repo for the bundles, the inbox and the results | `/tmp/preview-local` |
| `<STUB_SERVER>` | A 15-line Python HTTP server that answers GET from the folder and writes PUT bodies into it | `/tmp/presign_stub.py` |

Measured on 2026-12-07 (Lima, arm64): the boot reported after 18 s, generation 1 after 45 s, a redeploy after 36 s.
On Lima, the fence check reports `internet: open`, because Lima has no security group. On EC2 the same check must
report `blocked`. Every other check must report `blocked` in both places.
