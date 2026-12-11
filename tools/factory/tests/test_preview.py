"""factory preview (stage A) against fake EC2 and S3 clients: no cloud call in the tests."""

import io
import json
import tarfile
from datetime import UTC, datetime, timedelta

import pytest
from factory import preview
from factory.preview import Preview, PreviewError

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
RUN = "20261207T120000Z"
BASE_KEY = "0123456789abcdef"
KEY = "ticket-fla-4"
SHA = "abc123def4567890abc123def4567890abc12345"
BUCKET = "latica-factory-preview"


class FakeEc2:
    def __init__(self, instances=None):
        self.instances = instances or []  # dicts: id, key, run, state, launched
        self.calls = []

    def describe_instances(self, Filters):
        wanted = {f["Name"]: f["Values"] for f in Filters}
        keys = wanted.get(f"tag:{preview.TAG}", ["*"])
        found = [
            {
                "InstanceId": i["id"],
                "LaunchTime": i["launched"],
                "PrivateIpAddress": "10.40.16.9",
                "Tags": [
                    {"Key": preview.TAG, "Value": i["key"]},
                    {"Key": preview.RUN_TAG, "Value": i["run"]},
                ],
            }
            for i in self.instances
            if i["state"] in wanted.get("instance-state-name", [i["state"]])
            and (keys == ["*"] or i["key"] in keys)
        ]
        return {"Reservations": [{"Instances": found}] if found else []}

    def run_instances(self, **kwargs):
        self.calls.append(("run", kwargs))
        tags = {t["Key"]: t["Value"] for t in kwargs["TagSpecifications"][0]["Tags"]}
        self.instances.append(
            {
                "id": "i-new",
                "key": tags[preview.TAG],
                "run": tags[preview.RUN_TAG],
                "state": "pending",
                "launched": NOW,
            }
        )
        return {"Instances": [{"InstanceId": "i-new", "PrivateIpAddress": "10.40.16.20"}]}

    def terminate_instances(self, InstanceIds):
        self.calls.append(("terminate", InstanceIds))
        for i in self.instances:
            if i["id"] in InstanceIds:
                i["state"] = "shutting-down"

    def kinds(self):
        return [c[0] for c in self.calls]


class FakeS3:
    def __init__(self):
        self.objects = {}

    def upload_file(self, Filename, Bucket, Key):
        self.objects[Key] = b"tar"

    def put_object(self, Bucket, Key, Body, **kw):
        self.objects[Key] = Body if isinstance(Body, bytes) else Body.encode()

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}

    def list_objects_v2(self, Bucket, Prefix):
        return {"KeyCount": sum(1 for k in self.objects if k.startswith(Prefix))}

    def generate_presigned_url(self, ClientMethod, Params, ExpiresIn):
        return f"https://s3/{ClientMethod}/{Params['Key']}?ttl={ExpiresIn}"

    def inbox(self, key=KEY, run=RUN):
        return json.loads(self.objects[preview.paths(key, run)["inbox"]])


def results_tar(status):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = json.dumps(status).encode()
        info = tarfile.TarInfo("status.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


GOOD = {
    "status": "ready",
    "fidelity": "real: Postgres 17 · stand-in: S3 (versitygw)",
    "timings": {"total": 75},
    "fence": {"passed": True, "checks": [{"name": "internet", "result": "blocked", "detail": ""}]},
    "e2e": {"exit_code": 0},
}


BOOTED = {"generation": 0, "status": "ready", "timings": {"boot": 95}}


def make(ec2=None, s3=None, vm=None, sleeps=None, boot=True):
    """`vm` plays the VM: on each sleep it reports its boot (when `boot`), then answers the generation the inbox
    names with that status."""
    s3 = s3 if s3 is not None else FakeS3()
    slept = sleeps if sleeps is not None else []

    def sleep(seconds):
        slept.append(seconds)
        if boot:
            s3.objects[preview.paths(KEY, RUN)["results"](0)] = results_tar(BOOTED)
        if vm is not None:
            g = s3.inbox()["generation"]
            s3.objects[preview.paths(KEY, RUN)["results"](g)] = results_tar(vm | {"generation": g})

    return Preview(
        ec2=ec2 or FakeEc2(), s3=s3, bucket=BUCKET, now=lambda: NOW, sleep=sleep, wait_s=60, boot_wait_s=60
    )


def live_vm():
    return FakeEc2([{"id": "i-live", "key": KEY, "run": RUN, "state": "running", "launched": NOW}])


def started(s3=None):
    """A VM that start() launched: its desired state and inbox are in S3."""
    s3 = s3 if s3 is not None else FakeS3()
    ec2 = FakeEc2()
    p = make(ec2=ec2, s3=s3)
    p.store_base(BASE_KEY, "base.tar", {"base_images": ["postgres:17"]})
    p.start(KEY, BASE_KEY, base_images=["postgres:17"])
    return ec2, s3


# --- keys and user data ---------------------------------------------------------------------------------------


def test_a_vm_key_names_the_ticket_or_the_pr():
    assert preview.vm_key(ticket="FLA-4") == "ticket-fla-4"
    assert preview.vm_key(pr=11) == "pr-11"


def test_paths_put_each_vm_run_in_its_own_folder():
    p = preview.paths(KEY, RUN)
    assert p["inbox"] == f"previews/{KEY}/{RUN}/inbox.json"
    assert p["payload"](3) == f"previews/{KEY}/{RUN}/payload-3.tar"
    assert p["results"](3) == f"previews/{KEY}/{RUN}/results-3.tar.gz"


def test_user_data_downloads_the_base_and_starts_with_the_inbox():
    text = preview.user_data("https://s3/get?a=1&b=2", "https://s3/inbox?a=1&b=2")
    assert "'https://s3/get?a=1&b=2'" in text and "INBOX_URL='https://s3/inbox?a=1&b=2'" in text
    assert "bootstrap.sh" in text and len(text.encode()) < 16 * 1024


def test_user_data_copies_the_vm_log_to_the_serial_console():
    """FLA-5: the VM has no identity and no shell access; after the run job terminated it, nothing told why it was
    silent. `aws ec2 get-console-output` reads the serial console, also for a terminated VM for a while."""
    text = preview.user_data("https://s3/get", "https://s3/inbox")
    assert "tee -a /var/log/preview-bootstrap.log >/dev/console" in text
    # The redirect comes first, so the download and the unpacking show up too.
    assert text.index("/dev/console") < text.index("curl")


# --- start ----------------------------------------------------------------------------------------------------


def test_start_launches_from_the_template_with_the_key_and_run_tags_and_no_identity():
    ec2, s3 = started()
    run = next(c[1] for c in ec2.calls if c[0] == "run")
    assert run["LaunchTemplate"] == {"LaunchTemplateName": preview.LAUNCH_TEMPLATE, "Version": "$Default"}
    assert "IamInstanceProfile" not in run
    tags = {t["Key"]: t["Value"] for t in run["TagSpecifications"][0]["Tags"]}
    assert tags[preview.TAG] == KEY and tags[preview.RUN_TAG] == RUN
    assert {s["ResourceType"] for s in run["TagSpecifications"]} == {"instance", "volume"}
    assert not any(k.startswith(f"previews/{KEY}/") and k.endswith(".tar") for k in s3.objects)
    assert f"previews/bases/{BASE_KEY}/base.tar" in run["UserData"]


def test_start_launches_the_apps_vm_size_when_it_names_one():
    ec2 = FakeEc2()
    p = make(ec2=ec2, s3=FakeS3())
    p.start(KEY, BASE_KEY, base_images=[], instance_type="m6i.xlarge")
    run = next(c[1] for c in ec2.calls if c[0] == "run")
    assert run["InstanceType"] == "m6i.xlarge"


def test_start_keeps_the_templates_vm_size_by_default():
    ec2, _ = started()
    run = next(c[1] for c in ec2.calls if c[0] == "run")
    assert "InstanceType" not in run


def test_start_writes_generation_0_into_the_inbox():
    _, s3 = started()
    box = s3.inbox()
    assert box["generation"] == 0 and box["payload"] == "" and box["stop"] is False
    assert box["results"].startswith(f"https://s3/put_object/previews/{KEY}/{RUN}/results-0")
    assert box["boot"].startswith(f"https://s3/put_object/previews/{KEY}/{RUN}/results-0")
    assert box["next"].startswith(f"https://s3/get_object/previews/{KEY}/{RUN}/inbox.json")


def test_start_reuses_a_live_vm_of_the_same_key():
    ec2 = live_vm()
    vm = make(ec2=ec2).start(KEY, "base.tar", base_images=[])
    assert vm.instance_id == "i-live"
    assert "run" not in ec2.kinds()


def test_start_refuses_over_the_cap():
    ec2 = FakeEc2(
        [
            {"id": f"i-{n}", "key": f"pr-{n}", "run": RUN, "state": "running", "launched": NOW}
            for n in (1, 2, 3)
        ]
    )
    with pytest.raises(PreviewError, match="3 previews"):
        make(ec2=ec2).start(KEY, "base.tar", base_images=[])
    assert "run" not in ec2.kinds()


# --- deploy ---------------------------------------------------------------------------------------------------


def test_deploy_writes_the_next_generation_and_returns_its_results():
    ec2, s3 = started()
    result = make(ec2=ec2, s3=s3, vm=GOOD).deploy(KEY, "payload.tar")
    assert result.ok and result.url == "http://10.40.16.9:30080"
    assert s3.inbox()["generation"] == 1
    assert s3.inbox()["payload"].startswith(f"https://s3/get_object/previews/{KEY}/{RUN}/payload-1.tar")
    assert f"previews/{KEY}/{RUN}/payload-1.tar" in s3.objects


def test_each_deploy_is_a_new_generation():
    ec2, s3 = started()
    p = make(ec2=ec2, s3=s3, vm=GOOD)
    p.deploy(KEY, "payload.tar")
    p.deploy(KEY, "payload.tar")
    assert s3.inbox()["generation"] == 2


def test_deploy_without_a_vm_fails():
    with pytest.raises(PreviewError, match="no preview VM"):
        make().deploy(KEY, "payload.tar")


def test_the_base_images_come_back_for_the_payload():
    ec2, s3 = started()
    assert make(ec2=ec2, s3=s3).base_images(KEY) == ["postgres:17"]


def test_an_open_fence_terminates_the_vm():
    ec2, s3 = started()
    bad = GOOD | {
        "fence": {"passed": False, "checks": [{"name": "internet", "result": "open", "detail": ""}]}
    }
    result = make(ec2=ec2, s3=s3, vm=bad).deploy(KEY, "payload.tar")
    assert not result.ok and ("terminate", ["i-new"]) in ec2.calls


def test_a_failed_boot_terminates_the_vm():
    ec2, s3 = started()
    boot = {"generation": 0, "status": "failed", "failed_step": "k3s ready", "timings": {}}

    def sleep(seconds):
        s3.objects[preview.paths(KEY, RUN)["results"](0)] = results_tar(boot)

    p = Preview(ec2=ec2, s3=s3, bucket=BUCKET, now=lambda: NOW, sleep=sleep, wait_s=60, boot_wait_s=60)
    result = p.deploy(KEY, "payload.tar")
    assert not result.ok and ("terminate", ["i-new"]) in ec2.calls
    assert result.status["failed_step"] == "boot: k3s ready"


def test_the_deploy_wait_starts_after_the_boot():
    """FLA-5: the VM booted for minutes inside the run job's 15-minute deploy wait. The boot has its own limit."""
    ec2, s3 = started()
    rounds = []

    def sleep(seconds):
        rounds.append(seconds)
        if len(rounds) == 5:  # the boot takes 50 s of the 60 s boot limit
            s3.objects[preview.paths(KEY, RUN)["results"](0)] = results_tar(BOOTED)
        if len(rounds) == 10:  # the deploy takes 50 s more: 100 s in all, past the 60 s deploy limit
            s3.objects[preview.paths(KEY, RUN)["results"](1)] = results_tar(GOOD | {"generation": 1})

    p = Preview(ec2=ec2, s3=s3, bucket=BUCKET, now=lambda: NOW, sleep=sleep, wait_s=60, boot_wait_s=60)
    assert p.deploy(KEY, "payload.tar").ok


def test_no_boot_in_time_terminates_the_vm():
    ec2, s3 = started()
    sleeps = []
    result = make(ec2=ec2, s3=s3, sleeps=sleeps, boot=False).deploy(KEY, "payload.tar")
    assert result.status["failed_step"] == "no boot in time"
    assert ("terminate", ["i-new"]) in ec2.calls and sum(sleeps) >= 60


def test_a_failed_deploy_or_failed_ui_tests_keep_the_vm():
    for status in (
        GOOD | {"e2e": {"exit_code": 1}},
        {"status": "failed", "failed_step": "app ready", "timings": {}},
    ):
        ec2, s3 = started()
        result = make(ec2=ec2, s3=s3, vm=status).deploy(KEY, "payload.tar")
        assert not result.ok
        assert "terminate" not in ec2.kinds()


def test_no_results_in_time_terminates_the_vm():
    ec2, s3 = started()
    sleeps = []
    result = make(ec2=ec2, s3=s3, sleeps=sleeps).deploy(KEY, "payload.tar")
    assert result.status["failed_step"] == "no results in time"
    assert ("terminate", ["i-new"]) in ec2.calls and sum(sleeps) >= 60


# --- refresh, down, reap --------------------------------------------------------------------------------------


def test_refresh_re_signs_the_inbox_of_every_live_vm_and_keeps_its_generation():
    ec2, s3 = started()
    make(ec2=ec2, s3=s3, vm=GOOD).deploy(KEY, "payload.tar")
    s3.objects[preview.paths(KEY, RUN)["inbox"]] = b'{"stale": true}'
    assert make(ec2=ec2, s3=s3).refresh() == [KEY]
    assert s3.inbox()["generation"] == 1


def test_down_terminates_every_vm_of_the_key():
    ec2 = FakeEc2(
        [
            {"id": "i-a", "key": KEY, "run": RUN, "state": "running", "launched": NOW},
            {"id": "i-b", "key": "pr-8", "run": RUN, "state": "running", "launched": NOW},
        ]
    )
    assert make(ec2=ec2).down(KEY) == ["i-a"]


def test_reap_terminates_previews_older_than_7_days():
    ec2 = FakeEc2(
        [
            {
                "id": "i-old",
                "key": "pr-1",
                "run": RUN,
                "state": "running",
                "launched": NOW - timedelta(days=8),
            },
            {
                "id": "i-new",
                "key": "pr-2",
                "run": RUN,
                "state": "running",
                "launched": NOW - timedelta(days=1),
            },
        ]
    )
    assert make(ec2=ec2).reap() == ["i-old"]


def test_live_keys_lists_the_keys_of_running_vms():
    assert make(ec2=live_vm()).live_keys() == {KEY}


# --- the PR comment -------------------------------------------------------------------------------------------


def test_summary_names_the_url_what_was_real_the_fence_and_the_tests():
    ec2, s3 = started()
    result = make(ec2=ec2, s3=s3, vm=GOOD).deploy(KEY, "payload.tar")
    text = preview.summary(result, SHA)
    assert "http://10.40.16.9:30080" in text and "real: Postgres 17" in text
    assert "Fence" in text and "blocked" in text and "UI tests passed" in text
    assert "1.2 min" in text


def test_summary_of_an_open_fence_names_the_fence():
    ec2, s3 = started()
    bad = GOOD | {
        "fence": {"passed": False, "checks": [{"name": "instance metadata", "result": "open", "detail": ""}]}
    }
    text = preview.summary(make(ec2=ec2, s3=s3, vm=bad).deploy(KEY, "payload.tar"), SHA)
    assert "fence check found an open path" in text and "bootstrap failed" not in text


class LaggingEc2(FakeEc2):
    """EC2's search lags a launch: factory-preview #6 launched a VM, and the same second's search found nothing."""

    def __init__(self, hidden_reads):
        super().__init__()
        self.hidden_reads = hidden_reads

    def describe_instances(self, Filters):
        if self.hidden_reads:
            self.hidden_reads -= 1
            return {"Reservations": []}
        return super().describe_instances(Filters)


def test_a_just_launched_vm_is_found_after_ec2_catches_up():
    s3 = FakeS3()
    ec2 = LaggingEc2(hidden_reads=0)
    make(ec2=ec2, s3=s3).start(KEY, "base.tar", base_images=["postgres:17"])
    ec2.hidden_reads = 3
    sleeps = []
    assert make(ec2=ec2, s3=s3, sleeps=sleeps).base_images(KEY) == ["postgres:17"]
    assert len(sleeps) == 3


def test_a_vm_that_never_shows_up_fails_after_a_minute():
    sleeps = []
    with pytest.raises(PreviewError, match="no preview VM"):
        make(ec2=LaggingEc2(hidden_reads=1000), sleeps=sleeps).deploy(KEY, "payload.tar")
    assert 60 <= sum(sleeps) <= 70


def test_the_summary_says_the_vm_is_gone_only_when_it_was_terminated():
    ec2, s3 = started()
    kept = make(ec2=ec2, s3=s3, vm={"status": "failed", "failed_step": "app ready", "timings": {}})
    text = preview.summary(kept.deploy(KEY, "payload.tar"), SHA)
    assert "app ready" in text and "is gone" not in text and "stays up" in text

    ec2, s3 = started()
    text = preview.summary(make(ec2=ec2, s3=s3, boot=False).deploy(KEY, "payload.tar"), SHA)
    assert "no boot in time" in text and "the VM is gone" in text

    text = preview.summary(preview.Result(False, {"status": "failed", "failed_step": "no preview VM"}), SHA)
    assert "is gone" not in text and "stays up" not in text


# --- the base cache ---------------------------------------------------------------------------------------------


def test_a_base_is_cached_only_after_its_upload_finished():
    s3 = FakeS3()
    p = make(s3=s3)
    assert p.cached_base(BASE_KEY) is None
    order = []
    s3.upload_file = lambda Filename, Bucket, Key: order.append(Key)
    put = s3.put_object
    s3.put_object = lambda Bucket, Key, Body, **kw: (order.append(Key), put(Bucket, Key, Body))
    p.store_base(BASE_KEY, "base.tar", {"base_images": ["postgres:17"]})
    assert order == [f"previews/bases/{BASE_KEY}/base.tar", f"previews/bases/{BASE_KEY}/base.json"]
    assert p.cached_base(BASE_KEY) == {"base_images": ["postgres:17"]}


def test_two_vms_share_one_cached_base():
    s3 = FakeS3()
    ec2 = FakeEc2()
    p = make(ec2=ec2, s3=s3)
    p.store_base(BASE_KEY, "base.tar", {"base_images": []})
    p.start(KEY, BASE_KEY, base_images=[])
    p.start("ticket-fla-6", BASE_KEY, base_images=[])
    runs = [c[1]["UserData"] for c in ec2.calls if c[0] == "run"]
    assert len(runs) == 2 and all(f"previews/bases/{BASE_KEY}/base.tar" in u for u in runs)
    assert sum(1 for k in s3.objects if k.endswith(".tar")) == 1
