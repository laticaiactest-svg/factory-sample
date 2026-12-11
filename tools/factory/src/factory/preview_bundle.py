"""Build what a preview VM needs, on the Jenkins agent: a base bundle once, then one payload per deploy (stage A).

The VM has no internet and no AWS identity (Preview Dependencies v1.2, section 3.3), so the agent prepares
everything and the VM downloads it through presigned URLs.

Base bundle (built from main when factory-run starts; the VM boots from it while the agent codes):
    bootstrap.sh, vm_agent.py, fence_check.py    the boot, the inbox loop, the fence check
    k3s                                          the k3s binary, checked against k3s.lock
    images/*.tar, *.tar.zst                      k3s imports these at its first start: the chart's other images
                                                 (Postgres, versitygw), the test image and k3s's own images
    manifests/*.yaml, jobs/*.yaml                the namespace and the fence; the fence check and UI test jobs
    meta.json                                    app, k3s version, base_images

Payload (built from the PR's commit for each deploy):
    images/*.tar                                 the app's images, and any chart image the base lacks
    app.yaml                                     the rendered chart (values-preview.yaml)
    e2e-tests/                                   the app's UI tests (apps/<app>/tests/e2e by default)
    meta.json                                    app, PR, SHA, fidelity line, probes, the app's URL

apps/<app>/preview.toml (preview_app.py) names the chart, the images the app builds, the VM size and the URL.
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
from datetime import date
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


def base_images(rendered: list[str], app_images: list[str]) -> list[str]:
    """The chart's images that the app doesn't build (Postgres, Trino, ...): the base bundle carries them."""
    missing = [i for i in app_images if i not in rendered]
    if missing:
        raise BundleError(f"preview.toml builds {missing}, but the chart never uses them")
    return [i for i in rendered if i not in app_images]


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
    repo: Path  # main for the base bundle, the PR checkout for a payload
    app: str  # apps/<app>
    out: Path  # the bundle tar to write
    pr: int = 0
    sha: str = ""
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


def payload_images(rendered: list[str], app_images: list[str], base: list[str]) -> list[str]:
    """The app's images first (always new), then every other chart image the base bundle lacks."""
    return [*app_images, *[i for i in base_images(rendered, app_images) if i not in base]]


def _config(spec: BundleSpec):
    from factory.preview_app import load

    return load(spec.repo, spec.app)


def _render(spec: BundleSpec) -> tuple[str, str]:
    c = _config(spec)
    chart, values = spec.repo / c.chart, spec.repo / c.values
    fidelity = fidelity_line(values.read_text())
    rendered = _sh(
        "helm", "template", spec.app, str(chart), "-f", str(values), "--namespace", "preview",
        capture_output=True,
    ).stdout  # fmt: skip
    return rendered, fidelity


def _app_images(spec: BundleSpec) -> list[str]:
    return [i.name for i in _config(spec).images]


def _pull(images: list[str], spec: BundleSpec) -> None:
    for image in images:
        source = pull_source(image, spec.mirror)
        _sh("docker", "pull", "-q", "--platform", f"linux/{spec.arch}", source)
        if source != image:
            _sh("docker", "tag", source, image)


def _tar(stage: Path, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out, "w") as tar:
        tar.add(stage, arcname=".")


def base_files() -> list[Path]:
    """Every file whose content goes into the base bundle (the README does not)."""
    files = [
        f
        for f in PREVIEW_DIR.rglob("*")
        if f.is_file() and f.name != "README.md" and "__pycache__" not in f.parts
    ]
    return sorted(files) + [HERE / "fence_check.py", HERE / "vm_agent.py"]


def base_key(spec: BundleSpec, today: date | None = None, files: list[Path] | None = None) -> str:
    """The cache key of the base bundle: 16 hex characters over everything that goes into it.

    The inputs: the base images that the chart names, the base files, the app, the arch, the mirror, and the ISO
    week. The rest of the rendered chart stays out: it holds a random password per render (factory-preview #9, #11). Tags like postgres:17 move, so a new week builds a new base. Example: the same main on Monday and
    on Sunday share a key; a change to vm_agent.py makes a new one.
    """
    rendered, _ = _render(spec)
    year, week, _ = (today or date.today()).isocalendar()
    h = hashlib.sha256()
    chart_base = "\n".join(base_images(images_in(rendered), _app_images(spec)))
    for part in (spec.app, spec.arch, spec.mirror, f"{year}-W{week:02d}", chart_base):
        h.update(part.encode() + b"\0")
    for f in files if files is not None else base_files():
        h.update(f.name.encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()[:16]


def build_base(spec: BundleSpec) -> dict:
    """What the VM needs before any code: k3s, the chart's other images, the test image, the fence, the agent.

    `spec.repo` is main. The VM boots from this while the agent codes; meta["base_images"] tells build_payload
    which images the VM already has.
    """
    rendered, _ = _render(spec)
    base = base_images(images_in(rendered), _app_images(spec))
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        for d in ("images", "manifests", "jobs"):
            (stage / d).mkdir()
        for sub in ("manifests", "jobs"):
            for f in sorted((PREVIEW_DIR / sub).glob("*.yaml")):
                shutil.copy(f, stage / sub / f.name)
        _sh(
            "docker", "buildx", "build", "--platform", f"linux/{spec.arch}", "--load", "-t", E2E_IMAGE,
            str(PREVIEW_DIR / "e2e"),
        )  # fmt: skip
        _pull(base, spec)
        for n, image in enumerate([*base, E2E_IMAGE]):
            _sh("docker", "save", "-o", str(stage / "images" / f"{n:02d}.tar"), image)
        version = _k3s(spec, stage)
        shutil.copy(PREVIEW_DIR / "bootstrap.sh", stage / "bootstrap.sh")
        for module in ("fence_check.py", "vm_agent.py"):
            shutil.copy(HERE / module, stage / module)
        meta = {"app": spec.app, "arch": spec.arch, "k3s": version, "base_images": base}
        (stage / "meta.json").write_text(json.dumps(meta, indent=2))
        _tar(stage, spec.out)
    return meta


def build_payload(spec: BundleSpec, base: list[str]) -> dict:
    """One deploy: the PR's app images, any chart image the base lacks, the rendered chart, the UI tests."""
    c = _config(spec)
    rendered, fidelity = _render(spec)
    images = payload_images(images_in(rendered), [i.name for i in c.images], base)
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        (stage / "images").mkdir()
        # vm_agent.py applies app.yaml into the namespace `preview`: helm template does not write a namespace.
        (stage / "app.yaml").write_text(rendered)
        for image in c.images:
            _sh(
                "docker", "buildx", "build", "--platform", f"linux/{spec.arch}", "--load", "-t", image.name,
                "-f", str(spec.repo / image.dockerfile), str(spec.repo / image.context),
            )  # fmt: skip
        _pull(images[len(c.images) :], spec)
        for n, image in enumerate(images):
            _sh("docker", "save", "-o", str(stage / "images" / f"{n:02d}.tar"), image)
        e2e = spec.repo / c.e2e if c.e2e else None
        shutil.copytree(e2e, stage / "e2e-tests") if e2e and e2e.is_dir() else (stage / "e2e-tests").mkdir()
        meta = {
            "app": spec.app,
            "pr": spec.pr,
            "sha": spec.sha,
            "fidelity": fidelity,
            "images": images,
            "probes": list(spec.probes),
            "url": c.url,
        }
        (stage / "meta.json").write_text(json.dumps(meta, indent=2))
        _tar(stage, spec.out)
    return meta
