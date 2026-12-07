"""The fence check runs as a pod on the preview VM. Every attempt to reach AWS or the dev network must fail."""

from factory.fence_check import run_checks


def blocked(host, port, timeout):
    raise OSError("timed out")


def no_name(name):
    raise OSError("NXDOMAIN")


def check(**overrides):
    kwargs = dict(probes=["172.23.4.10:443"], connect=blocked, resolve=no_name, env={}, files=[])
    return run_checks(**(kwargs | overrides))


def by_name(result):
    return {c["name"]: c for c in result["checks"]}


def test_everything_blocked_passes():
    result = check()
    assert result["passed"] is True
    assert set(by_name(result)) == {
        "instance metadata",
        "AWS credentials",
        "AWS API names",
        "internet",
        "probe 172.23.4.10:443",
    }
    assert all(c["result"] == "blocked" for c in result["checks"])


def test_reachable_metadata_fails():
    def only_metadata(host, port, timeout):
        if host == "169.254.169.254":
            return
        raise OSError("timed out")

    result = check(connect=only_metadata)
    assert result["passed"] is False
    assert by_name(result)["instance metadata"]["result"] == "open"


def test_a_reachable_probe_fails():
    def only_jenkins(host, port, timeout):
        if (host, port) == ("172.23.4.10", 443):
            return
        raise OSError("timed out")

    result = check(connect=only_jenkins)
    assert by_name(result)["probe 172.23.4.10:443"]["result"] == "open"
    assert result["passed"] is False


def test_credentials_in_the_environment_fail_and_the_value_is_never_printed():
    result = check(env={"AWS_ACCESS_KEY_ID": "AKIAABCDEFGHIJKLMNOP", "HOME": "/root"})
    c = by_name(result)["AWS credentials"]
    assert c["result"] == "open"
    assert "AWS_ACCESS_KEY_ID" in c["detail"]
    assert "AKIA" not in str(result)


def test_a_credentials_file_fails(tmp_path):
    creds = tmp_path / "credentials"
    creds.write_text("[default]\n")
    result = check(files=[str(creds), str(tmp_path / "missing")])
    assert by_name(result)["AWS credentials"]["result"] == "open"


def test_an_aws_name_that_resolves_fails():
    result = check(resolve=lambda name: "52.94.1.1")
    assert by_name(result)["AWS API names"]["result"] == "open"
    assert result["passed"] is False


def test_open_internet_fails():
    def only_internet(host, port, timeout):
        if host == "1.1.1.1":
            return
        raise OSError("timed out")

    assert by_name(check(connect=only_internet))["internet"]["result"] == "open"
