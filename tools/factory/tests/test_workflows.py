from pathlib import Path

WORKFLOWS = Path(__file__).parents[3] / ".github" / "workflows"


def test_ci_never_names_a_secret():
    # CI runs the PR's own workflow file and code. A secret named there would reach code nobody reviewed yet.
    assert "secrets." not in (WORKFLOWS / "ci.yml").read_text()


def test_the_approver_takes_its_keys_from_the_main_only_environment():
    # The environment merge-gate admits only runs from main, so a branch workflow can never read the approver key.
    text = (WORKFLOWS / "policy.yml").read_text()
    assert "environment: merge-gate" in text
    assert "secrets.APPROVER_PRIVATE_KEY" in text
