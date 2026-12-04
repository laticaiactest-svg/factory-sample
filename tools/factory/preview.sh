#!/usr/bin/env bash
# The simplified preview: run the app from the PR checkout on this VM and test it with Playwright.
# No cluster, no URL behind the VPN: the browser container shares the app container's network.
# Usage: tools/factory/preview.sh <repo-dir> <out-dir>
set -euo pipefail
repo=$1
out=$(cd "$2" && pwd)
tag="factory-preview:${BUILD_NUMBER:-local}"
app="factory-preview-${BUILD_NUMBER:-local}"

docker build -q -t "$tag" -f "$repo/apps/notes-api/Dockerfile" "$repo"
docker run -d --rm --name "$app" "$tag" >/dev/null
trap 'docker rm -f "$app" >/dev/null 2>&1 || true; docker rmi "$tag" >/dev/null 2>&1 || true' EXIT

mkdir -p "$out/screenshots"
docker run --rm --network "container:$app" \
  -v "$repo/apps/notes-api/tests/e2e:/e2e:ro" -v "$out:/out" -w /out \
  mcr.microsoft.com/playwright/python:v1.49.0-noble \
  bash -c 'pip install -q pytest pytest-playwright==0.6.2 playwright==1.49.0 && for i in $(seq 30); do curl -sf localhost:8000/ >/dev/null && break; sleep 1; done; pytest -q -p no:cacheprovider /e2e --junitxml=/out/e2e.xml'
