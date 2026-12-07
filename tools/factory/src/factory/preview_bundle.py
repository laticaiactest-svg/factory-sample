"""Build the preview bundle on the Jenkins agent: one tar with everything the preview VM needs.

The VM has no internet and no AWS identity (Preview Dependencies v1.2, section 3.3). So the agent, which has
both, prepares the whole preview: k3s for an offline install, every container image, the rendered chart, the
fence, the jobs and the e2e tests. The VM downloads the tar through one presigned URL and runs bootstrap.sh.

Bundle layout:
    bootstrap.sh                   runs on the VM (tools/factory/preview/bootstrap.sh)
    k3s                            the k3s binary, checked against k3s.lock
    images/*.tar, *.tar.zst        k3s imports these at its first start (offline install)
    manifests/*.yaml               k3s applies these at start: the namespace and the fence
    app/app.yaml                   the rendered chart; bootstrap.sh applies it into the namespace preview
    jobs/*.yaml                    the fence check and the e2e tests, applied when the app is ready
    e2e-tests/                     apps/<app>/tests/e2e from the PR
    fence_check.py                 this package's fence check
    meta.json                      app, PR, SHA, fidelity line, probes
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
PREVIEW_DIR = HERE.parents[1] / "preview"  # tools/factory/preview
E2E_IMAGE = "factory-e2e:preview"
FIDELITY_PREFIX = "# preview:"
_IMAGE = re.compile(r"^\s*(?:-\s*)?image:\s*[\"']?([^\"'\s]+)[\"']?\s*$", re.MULTILINE)


class BundleError(Exception):
    pass


def fidelity_line(values_text: str) -> str:
    """The header of values-preview.yaml: what is real and what is a stand-in. The PR comment copies it."""
    first = values_text.splitlines()[0] if values_text else ""
    if not first.startswith(FIDELITY_PREFIX):
        raise BundleError(f"values-preview.yaml must start with '{FIDELITY_PREFIX} real: … · stand-in: …'")
    return first[len(FIDELITY_PREFIX) :].strip()


def images_in(rendered: str) -> list[str]:
    """Every image the rendered chart uses, once, in order of first use."""
    return list(dict.fromkeys(_IMAGE.findall(rendered)))


def pull_source(image: str, mirror: str) -> str:
    """Docker official images (no slash, like postgres:17) come through our ECR pull-through cache."""
    if mirror and "/" not in image:
        return f"{mirror.rstrip('/')}/{image}"
    return image


def read_lock(path: Path) -> dict[str, str]:
    lock = {}
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            key, value = line.split("=", 1)
            lock[key.strip()] = value.strip()
    return lock


@dataclass
class BundleSpec:
    repo: Path  # the PR checkout
    app: str  # apps/<app>
    out: Path  # the bundle tar to write
    pr: int
    sha: str
    arch: str = "amd64"
    mirror: str = ""  # prefix for Docker official images, e.g. <ECR>/ecr-public/docker/library
    probes: tuple[str, ...] = ()  # host:port the fence check must NOT reach
    cache: Path = Path.home() / ".cache" / "factory-preview"


def _sh(*cmd: str, **kwargs) -> subprocess.CompletedProcess:
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=True, text=True, **kwargs)


def _fetch(url: str, dest: Path, sha256: str) -> Path:
    """Download once into the cache; check the checksum every time."""
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        with urllib.request.urlopen(url, timeout=300) as r, tmp.open("wb") as f:
            shutil.copyfileobj(r, f)
        tmp.replace(dest)
    digest = hashlib.sha256(dest.read_bytes()).hexdigest()
    if digest != sha256:
        dest.unlink()
        raise BundleError(f"checksum mismatch for {dest.name}: {digest}")
    return dest


def _k3s(spec: BundleSpec, stage: Path) -> str:
    lock = read_lock(PREVIEW_DIR / "k3s.lock")
    version, arch = lock["version"], spec.arch
    base = f"https://github.com/k3s-io/k3s/releases/download/{version.replace('+', '%2B')}"
    binary = "k3s" if arch == "amd64" else f"k3s-{arch}"
    cache = spec.cache / version
    shutil.copy(_fetch(f"{base}/{binary}", cache / binary, lock[f"k3s-{arch}"]), stage / "k3s")
    (stage / "k3s").chmod(0o755)
    airgap = f"k3s-airgap-images-{arch}.tar.zst"
    shutil.copy(_fetch(f"{base}/{airgap}", cache / airgap, lock[f"airgap-{arch}"]), stage / "images" / airgap)
    return version


def build(spec: BundleSpec) -> dict:
    chart = spec.repo / "apps" / spec.app / "chart"
    values = chart / "values-preview.yaml"
    fidelity = fidelity_line(values.read_text())
    platform = f"linux/{spec.arch}"
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        for d in ("images", "manifests", "jobs", "app"):
            (stage / d).mkdir()

        rendered = _sh(
            "helm", "template", spec.app, str(chart), "-f", str(values), "--namespace", "preview",
            capture_output=True,
        ).stdout  # fmt: skip
        # bootstrap.sh applies the app into the namespace `preview`: helm template does not write a namespace.
        (stage / "app" / "app.yaml").write_text(rendered)
        for f in sorted((PREVIEW_DIR / "manifests").glob("*.yaml")):
            shutil.copy(f, stage / "manifests" / f.name)
        for f in sorted((PREVIEW_DIR / "jobs").glob("*.yaml")):
            shutil.copy(f, stage / "jobs" / f.name)

        images = images_in(rendered)
        app_image = images[0]
        _sh(
            "docker", "buildx", "build", "--platform", platform, "--load", "-t", app_image,
            "-f", str(spec.repo / "apps" / spec.app / "Dockerfile"), str(spec.repo),
        )  # fmt: skip
        _sh(
            "docker", "buildx", "build", "--platform", platform, "--load", "-t", E2E_IMAGE,
            str(PREVIEW_DIR / "e2e"),
        )  # fmt: skip
        for image in images[1:]:
            source = pull_source(image, spec.mirror)
            _sh("docker", "pull", "-q", "--platform", platform, source)
            if source != image:
                _sh("docker", "tag", source, image)
        for n, image in enumerate([*images, E2E_IMAGE]):
            _sh("docker", "save", "-o", str(stage / "images" / f"{n:02d}.tar"), image)

        version = _k3s(spec, stage)
        shutil.copy(PREVIEW_DIR / "bootstrap.sh", stage / "bootstrap.sh")
        shutil.copy(HERE / "fence_check.py", stage / "fence_check.py")
        e2e = spec.repo / "apps" / spec.app / "tests" / "e2e"
        shutil.copytree(e2e, stage / "e2e-tests") if e2e.is_dir() else (stage / "e2e-tests").mkdir()

        meta = {
            "app": spec.app,
            "pr": spec.pr,
            "sha": spec.sha,
            "fidelity": fidelity,
            "arch": spec.arch,
            "k3s": version,
            "images": images,
            "probes": list(spec.probes),
        }
        (stage / "meta.json").write_text(json.dumps(meta, indent=2))
        spec.out.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(spec.out, "w") as tar:
            tar.add(stage, arcname=".")
    return meta
