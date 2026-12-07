"""factory preview up/down/reap against fake EC2 and S3 clients: no cloud call in the tests."""

import io
import json
import tarfile
from datetime import UTC, datetime, timedelta

import pytest
from factory import preview
from factory.preview import Preview, PreviewError

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
SHA = "abc123def4567890abc123def4567890abc12345"
RUN = "20261207T120000Z"  # NOW as a run id: each launch gets its own folder


class FakeEc2:
    def __init__(self, instances=None):
        self.instances = instances or []  # dicts: id, pr, sha, state, launched
        self.calls = []

    def describe_instances(self, Filters):
        self.calls.append(("describe", Filters))
        wanted = {f["Name"]: f["Values"] for f in Filters}
        found = []
        for i in self.instances:
            if i["state"] not in wanted.get("instance-state-name", [i["state"]]):
                continue
            if "tag:latica:factory-preview" in wanted and i["pr"] not in wanted["tag:latica:factory-preview"]:
                if wanted["tag:latica:factory-preview"] != ["*"]:
                    continue
            found.append(
                {
                    "InstanceId": i["id"],
                    "LaunchTime": i["launched"],
                    "PrivateIpAddress": "10.40.16.9",
                    "Tags": [{"Key": "latica:factory-preview", "Value": i["pr"]}],
                }
            )
        return {"Reservations": [{"Instances": found}] if found else []}

    def run_instances(self, **kwargs):
        self.calls.append(("run", kwargs))
        return {"Instances": [{"InstanceId": "i-new", "PrivateIpAddress": "10.40.16.20"}]}

    def terminate_instances(self, InstanceIds):
        self.calls.append(("terminate", InstanceIds))
        for i in self.instances:
            if i["id"] in InstanceIds:
                i["state"] = "shutting-down"

    def kinds(self):
        return [c[0] for c in self.calls if c[0] != "describe"]


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.uploads = []

    def upload_file(self, Filename, Bucket, Key):
        self.uploads.append((Filename, Bucket, Key))
        self.objects[Key] = b"bundle"

    def generate_presigned_url(self, ClientMethod, Params, ExpiresIn):
        return (
            f"https://s3.example/{ClientMethod}/{Params['Key']}?X-Amz-Signature=x&X-Amz-Expires={ExpiresIn}"
        )

    def list_objects_v2(self, Bucket, Prefix):
        return {"KeyCount": sum(1 for k in self.objects if k.startswith(Prefix))}

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}


def results_tar(status: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = json.dumps(status).encode()
        info = tarfile.TarInfo("status.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    buf.seek(0)
    return buf.read()


GOOD = {
    "status": "ready",
    "fidelity": "real: Postgres 17 · stand-in: S3 (versitygw)",
    "timings": {"total": 241},
    "fence": {"passed": True, "checks": [{"name": "internet", "result": "blocked", "detail": ""}]},
    "e2e": {"exit_code": 0},
}


def make(ec2=None, s3=None, results=None, sleeps=None):
    s3 = s3 or FakeS3()
    slept = sleeps if sleeps is not None else []

    def sleep(seconds):
        slept.append(seconds)
        if results is not None:
            s3.objects[preview.keys(7, SHA, RUN)["results"]] = results_tar(results)

    return Preview(
        ec2=ec2 or FakeEc2(), s3=s3, bucket="latica-factory-preview", now=lambda: NOW, sleep=sleep, wait_s=60
    )


def test_keys_use_the_pr_a_short_sha_and_the_run():
    k = preview.keys(7, SHA, RUN)
    assert k["bundle"] == f"previews/pr-7/abc123def456/{RUN}/bundle.tar"
    assert k["results"] == f"previews/pr-7/abc123def456/{RUN}/results.tar.gz"


def test_results_of_an_earlier_run_of_the_same_commit_are_never_read():
    """factory-preview #2 read #1's results for the same PR and SHA, and terminated its own new VM."""
    s3 = FakeS3()
    s3.objects[preview.keys(7, SHA, "20261207T110000Z")["results"]] = results_tar(GOOD)
    ec2 = FakeEc2()
    result = make(ec2=ec2, s3=s3, results=None).up(pr=7, sha=SHA, bundle="bundle.tar")
    assert result.status["failed_step"] == "no results in time"


def test_user_data_downloads_the_bundle_and_runs_its_bootstrap():
    text = preview.user_data("https://s3/get?a=1&b=2", "https://s3/put?a=1&b=2")
    assert text.startswith("#!/bin/bash")
    assert "'https://s3/get?a=1&b=2'" in text  # quoted: the & must not end the command
    assert "bootstrap.sh" in text
    assert len(text.encode()) < 16 * 1024


def test_up_terminates_the_old_preview_of_the_pr_first():
    ec2 = FakeEc2([{"id": "i-old", "pr": "pr-7", "sha": "x", "state": "running", "launched": NOW}])
    p = make(ec2=ec2, results=GOOD)
    p.up(pr=7, sha=SHA, bundle="bundle.tar")
    assert ec2.kinds()[:2] == ["terminate", "run"]
    assert ec2.calls[1] == ("terminate", ["i-old"]) or ("terminate", ["i-old"]) in ec2.calls


def test_up_launches_from_the_template_with_tags_and_no_identity():
    ec2 = FakeEc2()
    s3 = FakeS3()
    make(ec2=ec2, s3=s3, results=GOOD).up(pr=7, sha=SHA, bundle="bundle.tar")
    assert s3.uploads == [
        ("bundle.tar", "latica-factory-preview", f"previews/pr-7/abc123def456/{RUN}/bundle.tar")
    ]
    run = next(c[1] for c in ec2.calls if c[0] == "run")
    assert run["LaunchTemplate"] == {"LaunchTemplateName": preview.LAUNCH_TEMPLATE, "Version": "$Default"}
    assert run["MinCount"] == run["MaxCount"] == 1
    assert "IamInstanceProfile" not in run
    tags = {t["Key"]: t["Value"] for spec in run["TagSpecifications"] for t in spec["Tags"]}
    assert tags["latica:factory-preview"] == "pr-7"
    assert tags["latica:sha"] == SHA
    assert {spec["ResourceType"] for spec in run["TagSpecifications"]} == {"instance", "volume"}
    assert "bootstrap.sh" in run["UserData"]


def test_up_refuses_over_the_cap_of_live_previews():
    others = [
        {"id": f"i-{n}", "pr": f"pr-{n}", "sha": "x", "state": "running", "launched": NOW} for n in (1, 2, 3)
    ]
    ec2 = FakeEc2(others)
    with pytest.raises(PreviewError, match="3 previews"):
        make(ec2=ec2).up(pr=7, sha=SHA, bundle="bundle.tar")
    assert "run" not in ec2.kinds()


def test_up_returns_the_results_and_the_url():
    result = make(results=GOOD).up(pr=7, sha=SHA, bundle="bundle.tar")
    assert result.ok
    assert result.url == "http://10.40.16.20:30080"
    assert result.status["fidelity"].startswith("real: Postgres 17")


def test_a_failed_bootstrap_terminates_the_vm():
    ec2 = FakeEc2()
    result = make(ec2=ec2, results={"status": "failed", "failed_step": "app ready", "timings": {}}).up(
        pr=7, sha=SHA, bundle="bundle.tar"
    )
    assert not result.ok
    assert ("terminate", ["i-new"]) in ec2.calls


def test_an_open_fence_terminates_the_vm():
    ec2 = FakeEc2()
    bad = GOOD | {
        "fence": {"passed": False, "checks": [{"name": "internet", "result": "open", "detail": ""}]}
    }
    result = make(ec2=ec2, results=bad).up(pr=7, sha=SHA, bundle="bundle.tar")
    assert not result.ok
    assert ("terminate", ["i-new"]) in ec2.calls


def test_failed_e2e_tests_keep_the_vm_for_the_reviewer():
    ec2 = FakeEc2()
    result = make(ec2=ec2, results=GOOD | {"e2e": {"exit_code": 1}}).up(pr=7, sha=SHA, bundle="bundle.tar")
    assert not result.ok
    assert "terminate" not in ec2.kinds()


def test_no_results_before_the_limit_terminates_the_vm():
    ec2 = FakeEc2()
    sleeps = []
    result = make(ec2=ec2, results=None, sleeps=sleeps).up(pr=7, sha=SHA, bundle="bundle.tar")
    assert not result.ok
    assert result.status["failed_step"] == "no results in time"
    assert ("terminate", ["i-new"]) in ec2.calls
    assert sum(sleeps) >= 60


def test_down_terminates_every_vm_of_the_pr():
    ec2 = FakeEc2(
        [
            {"id": "i-a", "pr": "pr-7", "sha": "x", "state": "running", "launched": NOW},
            {"id": "i-b", "pr": "pr-7", "sha": "y", "state": "pending", "launched": NOW},
            {"id": "i-c", "pr": "pr-8", "sha": "z", "state": "running", "launched": NOW},
        ]
    )
    assert make(ec2=ec2).down(pr=7) == ["i-a", "i-b"]
    assert ec2.calls[-1] == ("terminate", ["i-a", "i-b"])


def test_down_without_a_vm_does_nothing():
    ec2 = FakeEc2()
    assert make(ec2=ec2).down(pr=7) == []
    assert "terminate" not in ec2.kinds()


def test_reap_terminates_previews_older_than_7_days():
    ec2 = FakeEc2(
        [
            {
                "id": "i-old",
                "pr": "pr-1",
                "sha": "x",
                "state": "running",
                "launched": NOW - timedelta(days=8),
            },
            {
                "id": "i-new",
                "pr": "pr-2",
                "sha": "y",
                "state": "running",
                "launched": NOW - timedelta(days=1),
            },
        ]
    )
    assert make(ec2=ec2).reap() == ["i-old"]


def test_summary_names_what_was_real_the_fence_and_the_tests():
    result = make(results=GOOD).up(pr=7, sha=SHA, bundle="bundle.tar")
    text = preview.summary(result, SHA)
    assert "http://10.40.16.20:30080" in text
    assert "real: Postgres 17" in text
    assert "Fence" in text and "blocked" in text
    assert "UI tests passed" in text
    assert "4.0 min" in text


def test_summary_of_an_open_fence_names_the_fence_not_the_bootstrap():
    bad = GOOD | {
        "fence": {"passed": False, "checks": [{"name": "instance metadata", "result": "open", "detail": ""}]}
    }
    text = preview.summary(make(results=bad).up(pr=7, sha=SHA, bundle="bundle.tar"), SHA)
    assert "fence check found an open path" in text
    assert "bootstrap failed" not in text
