"""apps/<app>/preview.toml: what the factory builds and runs for one app's preview.

Paths in the file are relative to the app's folder, except an image's build context, which is relative to the repo
root (a monorepo app copies shared libraries). The loader returns them relative to the repo root.

    url = "http://notes-api:8000"           # where the UI tests reach the app, inside the VM
    chart = "chart"                         # default; values = <chart>/values-preview.yaml
    instance_type = "m6i.xlarge"            # default: the launch template's size
    e2e = "tests/e2e"                       # default; "" means no UI tests
    [[images]]                              # one per image the app builds; the chart names each
    name = "notes-api:preview"
    dockerfile = "Dockerfile"
    context = "."                           # default: the repo root

The file is guarded (FAC-001): the agent can't pick its own VM size or images.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from factory.preview_bundle import BundleError

KEYS = {"url", "chart", "values", "instance_type", "e2e", "images"}


@dataclass(frozen=True)
class Image:
    name: str
    dockerfile: str
    context: str = "."


@dataclass(frozen=True)
class AppConfig:
    app: str
    chart: str
    values: str
    images: tuple[Image, ...]
    instance_type: str
    url: str
    e2e: str


def load(repo: Path, app: str) -> AppConfig:
    here = f"apps/{app}"
    path = Path(repo) / here / "preview.toml"
    if not path.is_file():
        raise BundleError(f"{here}/preview.toml is missing: the factory can't preview {app}")
    data = tomllib.loads(path.read_text())
    unknown = sorted(set(data) - KEYS)
    if unknown:
        raise BundleError(f"{here}/preview.toml: unknown keys {unknown}")
    if not data.get("url"):
        raise BundleError(f"{here}/preview.toml: url is required (where the UI tests reach the app)")
    raw = data.get("images", [])
    if not raw:
        raise BundleError(f"{here}/preview.toml: at least one image is required")
    names = [i["name"] for i in raw]
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise BundleError(f"{here}/preview.toml: {twice} listed twice")
    chart = f"{here}/{data.get('chart', 'chart')}"
    e2e = data.get("e2e", "tests/e2e")
    return AppConfig(
        app=app,
        chart=chart,
        values=f"{here}/{data['values']}" if "values" in data else f"{chart}/values-preview.yaml",
        images=tuple(Image(i["name"], f"{here}/{i['dockerfile']}", i.get("context", ".")) for i in raw),
        instance_type=data.get("instance_type", ""),
        url=data["url"],
        e2e=f"{here}/{e2e}" if e2e else "",
    )
