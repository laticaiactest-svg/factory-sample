import json

import pytest
from check.diff import read_diff
from check.rules import run_rules


def rules_of(findings):
    return sorted({f.rule for f in findings})


def check(repo, **kwargs):
    base = repo.git("rev-list", "--max-parents=0", "HEAD").strip()
    return run_rules(read_diff(repo.root, base, "HEAD"), **kwargs)


def test_a_small_change_in_scope_has_no_findings(repo):
    repo.write("apps/notes-api/src/notes_api/app.py", "def a():\n    return 2\n")
    repo.commit()
    result = check(repo, unit="apps/notes-api")
    assert result.findings == []


def test_fac001_a_guarded_path_blocks(repo):
    repo.write(".github/workflows/ci.yml", "on: push\n")
    repo.commit()
    result = check(repo, unit="apps/notes-api")
    assert "FAC-001" in rules_of(result.findings)
    assert result.blocked


def test_fac001_the_preview_values_are_guarded(repo):
    # The agent must not weaken its own preview, for example by turning Postgres into a fake.
    repo.write("apps/notes-api/chart/values-preview.yaml", "postgres:\n  inCluster: false\n")
    repo.commit()
    result = check(repo, unit="apps/notes-api")
    assert "FAC-001" in rules_of(result.findings)


@pytest.mark.parametrize(
    "path",
    ["apps/notes-api/preview.toml", "apps/researchpulse/deploy/helm/research-pulse/values-preview.yaml"],
)
def test_fac001_every_apps_preview_config_is_guarded(repo, path):
    # The agent must not pick its own VM size or images, nor weaken a preview whose chart lives elsewhere.
    repo.write(path, "x = 1\n")
    repo.commit()
    result = check(repo, unit="apps/notes-api")
    assert "FAC-001" in rules_of(result.findings)


def test_fac002_removing_an_assert_blocks(repo):
    repo.write("apps/notes-api/tests/test_app.py", "def test_a():\n    assert 1\n")
    repo.commit()
    result = check(repo, unit="apps/notes-api")
    assert rules_of(result.findings) == ["FAC-002"]


def test_fac002_deleting_a_test_function_blocks(repo):
    repo.write("apps/notes-api/tests/test_app.py", "def helper():\n    assert 1\n    assert 2\n")
    repo.commit()
    assert "FAC-002" in rules_of(check(repo, unit="apps/notes-api").findings)


def test_fac003_a_path_outside_the_unit_blocks(repo):
    repo.write("libs/common/src/common/x.py", "X = 1\n")
    repo.commit()
    assert rules_of(check(repo, unit="apps/notes-api").findings) == ["FAC-003"]


def test_scope_is_not_checked_without_a_unit(repo):
    repo.write("libs/common/src/common/x.py", "X = 1\n")
    repo.commit()
    assert check(repo).findings == []


def test_fac005_a_large_diff_blocks(repo):
    repo.write("apps/notes-api/src/notes_api/big.py", "".join(f"X{i} = {i}\n" for i in range(401)))
    repo.commit()
    assert "FAC-005" in rules_of(check(repo, unit="apps/notes-api").findings)


def test_fac006_a_new_dependency_is_a_fact_not_a_block(repo):
    repo.write(
        "apps/notes-api/pyproject.toml",
        '[project]\nname = "notes-api"\ndependencies = [\n    "fastapi>=0.115",\n    "requests>=2",\n]\n',
    )
    repo.commit()
    result = check(repo, unit="apps/notes-api")
    assert result.facts["new_dependencies"] == ["requests"]
    assert not result.blocked


def test_fac007_a_secret_blocks(repo):
    repo.write("apps/notes-api/src/notes_api/keys.py", 'KEY = "AKIAABCDEFGHIJKLMNOP"\n')
    repo.commit()
    assert "FAC-007" in rules_of(check(repo, unit="apps/notes-api").findings)


def test_fac004_changed_lines_must_be_covered(repo, tmp_path):
    repo.write("apps/notes-api/src/notes_api/app.py", "def a():\n    return 1\n\n\ndef b():\n    return 2\n")
    repo.commit()
    coverage = tmp_path / "coverage.json"
    coverage.write_text(
        json.dumps(
            {
                "files": {
                    "apps/notes-api/src/notes_api/app.py": {"executed_lines": [1, 2, 5], "missing_lines": [6]}
                }
            }
        )
    )
    result = check(repo, unit="apps/notes-api", coverage_file=coverage)
    assert rules_of(result.findings) == ["FAC-004"]
    assert result.facts["changed_line_coverage"] == 0.5


def test_ui_change_is_a_fact(repo):
    repo.write("apps/notes-api/src/notes_api/static/index.html", "<p>hi</p>\n")
    repo.commit()
    assert check(repo, unit="apps/notes-api").facts["ui_changed"] is True
