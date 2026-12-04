import json

from check.cli import main


def base_of(repo):
    return repo.git("rev-list", "--max-parents=0", "HEAD").strip()


def test_rules_prints_json_and_fails_on_a_block(repo, capsys):
    repo.write(".github/workflows/x.yml", "on: push\n")
    repo.commit()
    code = main(
        ["rules", "--root", str(repo.root), "--base", base_of(repo), "--head", "HEAD", "--format", "json"]
    )
    out = json.loads(capsys.readouterr().out)
    assert code == 1
    assert out["findings"][0]["rule"] == "FAC-001"


def test_rules_passes_a_clean_diff(repo, capsys):
    repo.write("apps/notes-api/src/notes_api/app.py", "def a():\n    return 3\n")
    repo.commit()
    code = main(["rules", "--root", str(repo.root), "--base", base_of(repo), "--unit", "apps/notes-api"])
    assert code == 0
    assert "no findings" in capsys.readouterr().out


def test_policy_reads_commit_authors_from_git(repo, capsys):
    repo.write("uv.lock", "version = 2\n")
    repo.git("add", "-A")
    repo.git("-c", "user.name=dependabot[bot]", "commit", "-q", "-m", "bump")
    code = main(["policy", "--root", str(repo.root), "--base", base_of(repo), "--format", "json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["class"] == "routine"
    assert out["auto_merge"] is True
