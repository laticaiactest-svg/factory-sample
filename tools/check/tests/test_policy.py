from check.policy import Change, risk_class


def change(paths, authors=("factory-sample-bot[bot]",), **facts):
    defaults = {"ui_changed": False, "new_dependencies": [], "escalations": []}
    defaults.update(facts)
    return Change(paths=list(paths), authors=list(authors), facts=defaults)


def test_bot_lockfile_bump_is_r0():
    assert risk_class(change(["uv.lock"], authors=["dependabot[bot]"])).name == "routine"


def test_bot_bump_of_lock_and_pyproject_is_r0():
    c = change(["uv.lock", "apps/notes-api/pyproject.toml"], authors=["dependabot[bot]"])
    assert risk_class(c).name == "routine"


def test_bot_bump_with_a_human_commit_is_not_r0():
    c = change(["uv.lock"], authors=["dependabot[bot]", "factory-sample-bot[bot]"])
    assert risk_class(c).name == "standard"


def test_docs_only_is_r0():
    assert risk_class(change(["README.md"])).name == "routine"


def test_code_change_is_r1():
    assert risk_class(change(["apps/notes-api/src/notes_api/app.py"])).name == "standard"


def test_new_dependency_raises_to_r2():
    c = change(["apps/notes-api/pyproject.toml", "uv.lock"], new_dependencies=["requests"])
    assert risk_class(c).name == "sensitive"


def test_escalation_raises_to_r2():
    c = change(["apps/notes-api/src/notes_api/app.py"], escalations=["FAC-010"])
    assert risk_class(c).name == "sensitive"


def test_ci_or_tools_is_r3_even_for_a_bot():
    assert risk_class(change([".github/workflows/ci.yml"], authors=["renovate[bot]"])).name == "out-of-scope"


def test_highest_class_wins():
    c = change(["README.md", ".github/dependabot.yml"])
    assert risk_class(c).name == "out-of-scope"


def test_auto_merge_only_for_r0_and_plain_r1():
    assert risk_class(change(["uv.lock"], authors=["dependabot[bot]"])).auto_merge
    assert risk_class(change(["apps/notes-api/src/notes_api/app.py"])).auto_merge
    ui = change(["apps/notes-api/src/notes_api/static/index.html"], ui_changed=True)
    assert not risk_class(ui).auto_merge
    assert not risk_class(change(["apps/notes-api/pyproject.toml"], new_dependencies=["x"])).auto_merge


def test_reasons_explain_the_class():
    result = risk_class(change(["apps/notes-api/pyproject.toml"], new_dependencies=["requests"]))
    assert any("requests" in r for r in result.reasons)


def test_a_persons_pr_is_never_auto_merged():
    c = change(["apps/notes-api/src/notes_api/app.py"], authors=["andrey"])
    decision = risk_class(c)
    assert decision.name == "standard"
    assert not decision.auto_merge
    assert any("person" in r for r in decision.reasons)
