"""apps/<app>/preview.toml: what the factory builds and runs for an app's preview."""

import pytest
from factory.preview_app import AppConfig, Image, load
from factory.preview_bundle import BundleError

NOTES = """
url = "http://notes-api:8000"
[[images]]
name = "notes-api:preview"
dockerfile = "Dockerfile"
"""

# Research Pulse in the monorepo: its chart sits deeper, it has three images and needs a bigger VM.
RESEARCH_PULSE = """
chart = "deploy/helm/research-pulse"
instance_type = "m6i.xlarge"
url = "http://research-pulse-router"
e2e = ""
[[images]]
name = "latica/research-pulse-backend:preview"
dockerfile = "backend/Dockerfile"
[[images]]
name = "latica/research-pulse-frontend:preview"
dockerfile = "frontend/Dockerfile"
[[images]]
name = "latica/research-pulse-mcp:preview"
dockerfile = "mcp/Dockerfile"
"""


def write(tmp_path, app, text):
    (tmp_path / "apps" / app).mkdir(parents=True)
    (tmp_path / "apps" / app / "preview.toml").write_text(text)
    return tmp_path


def test_a_small_app_needs_only_its_url_and_image(tmp_path):
    c = load(write(tmp_path, "notes-api", NOTES), "notes-api")
    assert c == AppConfig(
        app="notes-api",
        chart="apps/notes-api/chart",
        values="apps/notes-api/chart/values-preview.yaml",
        images=(Image("notes-api:preview", "apps/notes-api/Dockerfile", "."),),
        instance_type="",
        url="http://notes-api:8000",
        e2e="apps/notes-api/tests/e2e",
    )


def test_an_app_names_its_chart_its_images_its_vm_size_and_no_ui_tests(tmp_path):
    c = load(write(tmp_path, "researchpulse", RESEARCH_PULSE), "researchpulse")
    assert c.chart == "apps/researchpulse/deploy/helm/research-pulse"
    assert c.values == "apps/researchpulse/deploy/helm/research-pulse/values-preview.yaml"
    assert [i.dockerfile for i in c.images] == [
        "apps/researchpulse/backend/Dockerfile",
        "apps/researchpulse/frontend/Dockerfile",
        "apps/researchpulse/mcp/Dockerfile",
    ]
    assert {i.context for i in c.images} == {"."}
    assert c.instance_type == "m6i.xlarge"
    assert c.e2e == ""


@pytest.mark.parametrize(
    "text, problem",
    [
        ('url = "http://x"\n', "at least one image"),
        ('[[images]]\nname = "a:1"\ndockerfile = "D"\n', "url"),
        (
            'url = "http://x"\n[[images]]\nname = "a:1"\ndockerfile = "D"\n[[images]]\nname = "a:1"\ndockerfile = "E"\n',
            "twice",
        ),
        ('url = "http://x"\nsize = "big"\n[[images]]\nname = "a:1"\ndockerfile = "D"\n', "size"),
    ],
)
def test_a_wrong_config_is_refused_with_the_reason(tmp_path, text, problem):
    with pytest.raises(BundleError, match=problem):
        load(write(tmp_path, "app", text), "app")


def test_an_app_without_a_preview_config_is_refused(tmp_path):
    with pytest.raises(BundleError, match="apps/nope/preview.toml"):
        load(tmp_path, "nope")


def test_the_sample_app_has_a_config():
    from factory.preview_bundle import HERE

    c = load(HERE.parents[3], "notes-api")
    assert c.images[0].name == "notes-api:preview"
