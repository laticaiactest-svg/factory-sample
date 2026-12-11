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


def test_a_payload_carries_the_app_images_and_only_the_other_images_the_base_lacks():
    rendered = ["web:preview", "postgres:17", "api:preview", "redis:8"]
    app = ["api:preview", "web:preview"]
    assert payload_images(rendered, app, ["postgres:17", "versity/versitygw:v1.11.0"]) == [
        "api:preview",
        "web:preview",
        "redis:8",
    ]


def test_the_base_images_are_the_charts_images_that_the_app_does_not_build():
    from factory.preview_bundle import base_images

    rendered = ["web:preview", "postgres:17", "api:preview", "redis:8"]
    assert base_images(rendered, ["api:preview", "web:preview"]) == ["postgres:17", "redis:8"]


def test_an_app_image_that_the_chart_never_uses_is_refused():
    """A typo in preview.toml would build an image that nothing runs, and the chart would pull one that isn't there."""
    from factory.preview_bundle import base_images

    with pytest.raises(BundleError, match="api:preveiw"):
        base_images(["api:preview", "postgres:17"], ["api:preveiw"])


# --- the base cache key -------------------------------------------------------------------------------------------


def _key(tmp_path, monkeypatch, rendered=RENDERED, arch="amd64", mirror="", day=(2026, 12, 8), files=None):
    from datetime import date
    from pathlib import Path

    from factory import preview_bundle
    from factory.preview_bundle import BundleSpec, base_key

    monkeypatch.setattr(preview_bundle, "_render", lambda spec: (rendered, "real: Postgres 17"))
    spec = BundleSpec(repo=Path("."), app="notes-api", out=tmp_path / "base.tar", arch=arch, mirror=mirror)
    return base_key(spec, today=date(*day), files=files)


def test_the_base_key_is_stable_for_the_same_inputs_in_the_same_week(tmp_path, monkeypatch):
    monday, sunday = (
        _key(tmp_path, monkeypatch, day=(2026, 12, 7)),
        _key(tmp_path, monkeypatch, day=(2026, 12, 13)),
    )
    assert monday == sunday and len(monday) == 16


def test_the_base_key_changes_with_the_chart_the_arch_the_mirror_and_the_week(tmp_path, monkeypatch):
    """postgres:17 moves: a new week rebuilds the base, so a cached base is at most a week old."""
    first = _key(tmp_path, monkeypatch)
    assert _key(tmp_path, monkeypatch, rendered=RENDERED.replace("postgres:17", "postgres:18")) != first
    assert _key(tmp_path, monkeypatch, arch="arm64") != first
    assert _key(tmp_path, monkeypatch, mirror="123.dkr.ecr.us-east-1.amazonaws.com/x") != first
    assert _key(tmp_path, monkeypatch, day=(2026, 12, 14)) != first


def test_the_base_key_changes_when_a_file_of_the_base_changes(tmp_path, monkeypatch):
    agent = tmp_path / "vm_agent.py"
    agent.write_text("v1")
    first = _key(tmp_path, monkeypatch, files=[agent])
    agent.write_text("v2")
    assert _key(tmp_path, monkeypatch, files=[agent]) != first


def test_the_base_key_covers_every_file_the_base_carries():
    from factory.preview_bundle import base_files

    names = {f.name for f in base_files()}
    assert {"bootstrap.sh", "k3s.lock", "Dockerfile", "vm_agent.py", "fence_check.py"} <= names
    assert any(f.parent.name == "manifests" for f in base_files())
    assert any(f.parent.name == "jobs" for f in base_files())


def test_the_base_key_ignores_what_changes_on_every_render(tmp_path, monkeypatch):
    """factory-preview #9 and #11 (same commit, same week) built two bases: the chart makes a random password on
    each render (randAlphaNum). The base needs only the chart's images, so only they go into the key."""
    one = RENDERED + 'kind: Secret\nstringData:\n  POSTGRES_PASSWORD: "07E5MZxUnLqEqzu7"\n'
    two = RENDERED + 'kind: Secret\nstringData:\n  POSTGRES_PASSWORD: "2vkJqgcDIrL4fJGk"\n'
    assert _key(tmp_path, monkeypatch, rendered=one) == _key(tmp_path, monkeypatch, rendered=two)
