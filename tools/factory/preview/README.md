# The factory preview: one k3s VM per PR

The job `factory-preview` gives every factory PR its own preview VM. The VM runs the PR's app with the
services that `apps/<app>/chart/values-preview.yaml` names. Example: for `notes-api`, the VM runs a real
Postgres 17 and versitygw as the S3 stand-in.

## How the pieces talk

The preview VM sits in the app tier of the dev platform VPC (`10.40.0.0/16`). The Jenkins agents sit in the
old dev VPC (`172.23.0.0/20`), and no route joins the two VPCs. So the agent and the VM never talk directly.
They exchange two objects in the preview bucket:

1. The agent builds the bundle (`factory preview bundle`) and uploads it to `previews/pr-<n>/<sha12>/<run>/bundle.tar`; `<run>` is the launch time, so a second preview of the same commit never reads the first one's results.
2. The agent launches the VM from the launch template `latica-factory-preview`. The user data holds two
   presigned URLs: a GET URL for the bundle and a PUT URL for the results.
3. The VM downloads the bundle, and `bootstrap.sh` installs k3s offline. k3s imports the images, and the
   bootstrap applies the app, runs the fence check and the UI tests.
4. The VM uploads `results.tar.gz` (`status.json`, the fence result, the test output, the screenshots).
5. The agent reads the results, posts the summary on the PR, and terminates the VM when the preview failed.

The VM has no instance profile. Its security group allows outbound HTTPS only to the S3 prefix list, so the
VM reaches neither the internet nor Jenkins nor EKS. The fence check proves this on every preview.

| File | What it does |
|---|---|
| `bootstrap.sh` | Runs on the VM as root: k3s, the app, the fence check, the UI tests, the upload |
| `k3s.lock` | The k3s version and its checksums for both architectures |
| `manifests/` | k3s applies these at start: the namespace `preview` and the fence (copied from laticcino) |
| `jobs/` | The fence check and the UI tests, as Kubernetes Jobs |
| `e2e/Dockerfile` | The test image: Playwright, pytest, and Python for the fence check |

## Test the bootstrap locally

A developer runs the whole VM side on a Mac with Lima. The steps take about 5 minutes; the VM run itself
takes under a minute.

```bash
uv run --all-packages factory preview bundle --repo . --pr 0 --sha "$(git rev-parse HEAD)" \
  --arch arm64 --out <WORK_DIR>/bundle.tar
python3 <STUB_SERVER> <WORK_DIR>          # serves GET /bundle.tar, accepts PUT /results.tar.gz on :8765
limactl create --name=preview-test --cpus=4 --memory=6 --mount-none template://ubuntu-24.04
limactl start preview-test
uv run --all-packages python -c "from factory.preview import user_data; print(user_data(
  'http://host.lima.internal:8765/bundle.tar', 'http://host.lima.internal:8765/results.tar.gz'))" > userdata.sh
limactl copy userdata.sh preview-test:/tmp/userdata.sh
limactl shell preview-test sudo bash /tmp/userdata.sh
tar xzf <WORK_DIR>/results.tar.gz -C <WORK_DIR>/results && cat <WORK_DIR>/results/status.json
limactl delete -f preview-test
```

| Placeholder | What it means | Example |
|---|---|---|
| `<WORK_DIR>` | A folder outside the repo for the bundle and the results | `/tmp/preview-local` |
| `<STUB_SERVER>` | A 15-line Python HTTP server that answers GET from the folder and writes PUT bodies into it | `/tmp/presign_stub.py` |

On Lima, the fence check reports `internet: open`, because Lima has no security group. On EC2 the same check
must report `blocked`. Every other check must report `blocked` in both places.
