"""The bundle: everything the preview VM needs, because the VM has no internet and no AWS identity."""

import pytest
from factory.preview_bundle import BundleError, fidelity_line, images_in, payload_images, pull_source

RENDERED = """
---
apiVersion: apps/v1
kind: Deployment
spec:
  template:
    spec:
      containers:
        - name: app
          image: "notes-api:preview"
---
kind: Pod
spec:
  containers:
    - image: postgres:17
      name: db
    - name: s3
      image: versity/versitygw:v1.11.0
---
kind: Pod
spec:
  initContainers:
    - image: postgres:17
"""


def test_fidelity_line_comes_from_the_first_line():
    text = "# preview: real: Postgres 17 · stand-in: S3 (versitygw)\nimage: {}\n"
    assert fidelity_line(text) == "real: Postgres 17 · stand-in: S3 (versitygw)"


def test_values_without_the_header_are_refused():
    with pytest.raises(BundleError, match="# preview:"):
        fidelity_line("image:\n  tag: x\n")


def test_images_are_listed_once_in_order():
    assert images_in(RENDERED) == ["notes-api:preview", "postgres:17", "versity/versitygw:v1.11.0"]


def test_official_images_come_through_the_mirror():
    mirror = "123.dkr.ecr.us-east-1.amazonaws.com/ecr-public/docker/library"
    assert pull_source("postgres:17", mirror) == f"{mirror}/postgres:17"


def test_other_images_and_no_mirror_pull_directly():
    mirror = "123.dkr.ecr.us-east-1.amazonaws.com/ecr-public/docker/library"
    assert pull_source("versity/versitygw:v1.11.0", mirror) == "versity/versitygw:v1.11.0"
    assert pull_source("postgres:17", "") == "postgres:17"


def test_the_preview_files_are_found():
    from factory.preview_bundle import PREVIEW_DIR, read_lock

    assert (PREVIEW_DIR / "bootstrap.sh").is_file()
    lock = read_lock(PREVIEW_DIR / "k3s.lock")
    assert set(lock) == {"version", "k3s-amd64", "airgap-amd64", "k3s-arm64", "airgap-arm64"}


def test_a_payload_carries_the_app_and_only_the_images_the_base_lacks():
    rendered = ["notes-api:preview", "postgres:17", "redis:8"]
    assert payload_images(rendered, ["postgres:17", "versity/versitygw:v1.11.0"]) == [
        "notes-api:preview",
        "redis:8",
    ]
