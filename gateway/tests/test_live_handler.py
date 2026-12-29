"""The live tool function with stubbed SSM and S3 clients, a fake clock and a fake Lambda context: no
AWS, no network, no boto3, no waiting (Phase B2, decisions K1 and L1)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from gateway.functions import common
from gateway.functions.live import handler
from rl_common.errors import is_error
from rl_common.evidence import evidence_id

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT = "111122223333"
BUCKET = f"rl-evidence-{ACCOUNT}-eu-north-1"
FUNCTION_ARN = f"arn:aws:lambda:eu-north-1:{ACCOUNT}:function:rl-tool-live"
COMMAND_ID = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
FAKE_KEY = "AKIA" + "IOSFODNN7EXAMPLE"  # the documentation's example key, split so no scanner trips on it


class ClientError(Exception):
    """Shaped like botocore's ClientError: the code is in response["Error"]["Code"]."""

    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": "stub"}}


class Clock:
    """monotonic() and sleep() for the handler: sleeping moves the clock, nothing waits."""

    def __init__(self):
        self.now = 1000.0
        self.slept = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.slept += seconds


class FakeSSM:
    """The kill switch, one command and its invocations.

    `switch` is the parameter's value, or an exception to raise. `instances` maps an instance ID to
    the list of statuses that ListCommandInvocations reports on successive polls (the last one
    repeats; None: that instance is not listed yet); `appear_after` is the number of polls that list
    nothing yet. `result_reads` holds the instances whose output was asked for.
    """

    def __init__(self, clock: Clock):
        self.clock = clock
        self.switch: object = "true"
        self.instances: dict[str, list[str | None]] = {"i-0aaa1111bbbb2222c": ["InProgress", "Success"]}
        self.outputs: dict[str, dict] = {}
        self.result_reads: list[str] = []
        self.appear_after = 0
        self.send_error: Exception | None = None
        self.list_error: Exception | None = None
        self.reads = 0
        self.sent: list[dict] = []
        self.polls = 0
        self.hook: object = "off"  # the test hook's value, or an exception to raise
        self.hook_reads = 0

    def get_parameter(self, **kwargs):
        if kwargs == {"Name": "/rl/drill/tool-fault"}:
            self.hook_reads += 1
            if isinstance(self.hook, Exception):
                raise self.hook
            return {"Parameter": {"Name": kwargs["Name"], "Type": "String", "Value": self.hook}}
        assert kwargs == {"Name": "/rl/agent/enabled"}
        self.reads += 1
        if isinstance(self.switch, Exception):
            raise self.switch
        return {"Parameter": {"Name": kwargs["Name"], "Type": "String", "Value": self.switch}}

    def send_command(self, **kwargs):
        if self.send_error is not None:
            raise self.send_error
        self.sent.append(kwargs)
        return {"Command": {"CommandId": COMMAND_ID, "Status": "Pending", "TargetCount": 0}}

    def list_command_invocations(self, **kwargs):
        assert kwargs["CommandId"] == COMMAND_ID
        if self.list_error is not None:
            raise self.list_error
        if "NextToken" not in kwargs:  # a new poll; a second page belongs to the same one
            self.polls += 1
        if self.polls <= self.appear_after:
            return {"CommandInvocations": []}
        listed = [
            {"CommandId": COMMAND_ID, "InstanceId": i, "Status": s[min(self.polls - self.appear_after, len(s)) - 1]}
            for i, s in self.instances.items()
        ]
        listed = [invocation for invocation in listed if invocation["Status"] is not None]
        # Two pages when there is more than one instance, to prove that every page is read.
        if len(listed) > 1 and "NextToken" not in kwargs:
            return {"CommandInvocations": listed[:1], "NextToken": "page-2"}
        return {"CommandInvocations": listed[1:] if "NextToken" in kwargs else listed}

    def get_command_invocation(self, **kwargs):
        assert kwargs["CommandId"] == COMMAND_ID
        instance = kwargs["InstanceId"]
        self.result_reads.append(instance)
        status = self.instances[instance][-1]
        default = {"StandardOutputContent": f"profile node_disk on {instance}\nFilesystem  Size  Used Avail Use%\n/dev/nvme0n1p1 20G 19G 1G 95% /\n", "StandardErrorContent": ""}
        return {"CommandId": COMMAND_ID, "InstanceId": instance, "Status": status, **self.outputs.get(instance, default)}


class FakeS3:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.calls: list[dict] = []
        self.error: Exception | None = None

    def put_object(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        self.objects[kwargs["Key"]] = kwargs["Body"]
        return {"ETag": '"stub"'}


def context(tool: str = "live___get_evidence", arn: str = FUNCTION_ARN):
    custom = {"bedrockAgentCoreToolName": tool, "bedrockAgentCoreGatewayId": "rl-tools-live-abc"}
    return SimpleNamespace(client_context=SimpleNamespace(custom=custom), invoked_function_arn=arn)


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(handler, "_clock", fake)
    monkeypatch.setattr(handler, "_sleep", fake.sleep)
    monkeypatch.setattr(handler, "_SWITCH", None)
    return fake


@pytest.fixture
def ssm(monkeypatch, clock):
    fake = FakeSSM(clock)
    monkeypatch.setattr(handler, "_SSM", fake)
    return fake


@pytest.fixture
def s3(monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(handler, "_S3", fake)
    monkeypatch.setenv("EVIDENCE_BUCKET", BUCKET)
    return fake


@pytest.fixture(autouse=True)
def runbooks(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import build_runbook_map

    path = tmp_path / "runbook_map.json"
    path.write_text(build_runbook_map.render(build_runbook_map.build()), encoding="utf-8")
    monkeypatch.setattr(common, "RUNBOOK_MAP_PATH", path)
    monkeypatch.setattr(common, "_RUNBOOKS", None)
    return json.loads(path.read_text(encoding="utf-8"))


def evidence(profile: str = "node_disk", source: object = "live", **extra) -> dict:
    return handler.lambda_handler({"source": source, "profile": profile, **extra}, context())


def runbook(alert: str = "NodeFilesystemAlmostFull", source: object = "live") -> dict:
    return handler.lambda_handler({"source": source, "alert": alert}, context(tool="live___get_runbook"))


def log_lines(capsys) -> list[dict]:
    return [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]


# --- success: every text is stored before it is returned (L1, S2) -----------------------------------


def test_evidence_is_sent_by_tag_polled_read_and_stored_under_its_id(ssm, s3, clock):
    body = evidence()
    assert set(body) == {"text", "evidence_id", "truncated"}
    assert body["evidence_id"] == evidence_id(body["text"])
    assert body["text"].startswith("instance i-0aaa1111bbbb2222c status Success\nprofile node_disk on i-0aaa1111bbbb2222c\n")
    assert ssm.sent == [{
        "DocumentName": "rl-evidence",
        "Targets": [{"Key": "tag:RlLiveTarget", "Values": ["true"]}],
        "Parameters": {"profile": ["node_disk"]},
        "Comment": "rl-tool-live node_disk",
    }]
    assert s3.calls == [{
        "Bucket": BUCKET,
        "Key": f"live/{body['evidence_id']}.txt",
        "Body": body["text"].encode("utf-8"),
        "ContentType": "text/plain; charset=utf-8",
        "ExpectedBucketOwner": ACCOUNT,
    }]
    assert clock.slept == handler.POLL_INTERVAL  # one wait: InProgress, then Success


def test_the_tag_is_the_one_the_role_may_send_to():
    # A different tag in the policy would show only as `unavailable` (AccessDenied) in a live call.
    golden = json.loads((ROOT / "bootstrap" / "tests" / "golden" / "rl-tool-live.json").read_text(encoding="utf-8"))
    statements = golden["inline_policies"]["rl-tool-live"]["Statement"]
    key, value = handler.LIVE_TAG
    assert [s["Condition"] for s in statements if s["Action"] == "ssm:SendCommand" and "Condition" in s] == [
        {"StringEquals": {f"ssm:resourceTag/{key}": value}}
    ]


def test_a_valid_pod_is_passed_to_the_document(ssm, s3):
    evidence("k8s_workload", pod="orders-api-6f9c7d8b5-x2k9p")
    assert ssm.sent[0]["Parameters"] == {"profile": ["k8s_workload"], "pod": ["orders-api-6f9c7d8b5-x2k9p"]}


def test_the_text_is_redacted_before_it_is_hashed_stored_or_returned(ssm, s3):
    ssm.outputs["i-0aaa1111bbbb2222c"] = {"StandardOutputContent": f"aws_access_key_id = {FAKE_KEY}\nowner: ops@example.com\n", "StandardErrorContent": ""}
    body = evidence()
    stored = s3.objects[f"live/{body['evidence_id']}.txt"].decode("utf-8")
    assert stored == body["text"]
    assert FAKE_KEY not in stored and "ops@example.com" not in stored and "[REDACTED:" in stored


def test_a_failed_command_is_evidence_with_its_status_and_stderr(ssm, s3):
    ssm.instances = {"i-0aaa": ["InProgress", "Failed"]}
    ssm.outputs = {"i-0aaa": {"StandardOutputContent": "", "StandardErrorContent": "kubectl: connection refused\n"}}
    text = evidence("k8s_workload")["text"]
    assert text == "instance i-0aaa status Failed\n(no output)\n--- stderr ---\nkubectl: connection refused"


def test_a_long_output_is_cut_and_marked(ssm, s3):
    ssm.outputs["i-0aaa1111bbbb2222c"] = {"StandardOutputContent": "\n".join(f"line {n}" for n in range(3000)), "StandardErrorContent": ""}
    body = evidence()
    assert body["truncated"] is True and len(body["text"]) <= 4000


def test_get_runbook_answers_from_the_map_and_is_stored_too(ssm, s3, runbooks):
    body = runbook("NodeFilesystemAlmostFull")
    assert body["text"].startswith(f"Runbook for alert NodeFilesystemAlmostFull\nURL: {runbooks['NodeFilesystemAlmostFull']['url']}\n")
    assert list(s3.objects) == [f"live/{body['evidence_id']}.txt"]
    assert ssm.sent == [] and ssm.reads == 1  # the kill switch, and no command


# --- kill switch (K1) --------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["false", "False", "TRUE", "", "yes", " true"])
def test_any_value_but_true_disables_both_tools(ssm, s3, value):
    ssm.switch = value
    assert evidence() == {"error": "agent disabled", "retryable": False}
    assert runbook() == {"error": "agent disabled", "retryable": False}
    assert ssm.sent == [] and s3.calls == []


@pytest.mark.parametrize(
    "error",
    [
        ClientError("ParameterNotFound"),
        ClientError("AccessDeniedException"),
        type("EndpointConnectionError", (Exception,), {"__module__": "botocore.exceptions"})("no network"),
        KeyError("Parameter"),  # even a bug while reading means disabled
        ImportError("boto3"),
    ],
)
def test_a_read_error_disables_and_is_not_kept(ssm, s3, capsys, error):
    ssm.switch = error
    assert evidence() == {"error": "agent disabled", "retryable": False}
    ssm.switch = "true"
    assert "text" in evidence()  # the next call reads again
    assert ssm.reads == 2
    first = log_lines(capsys)[0]
    assert first["outcome"] == "agent disabled" and first["kill_switch_error"]


def test_a_read_value_is_kept_for_at_most_ten_seconds(ssm, s3, clock):
    ssm.switch = "false"
    assert runbook()["error"] == "agent disabled"
    ssm.switch = "true"
    clock.now += handler.KILL_SWITCH_SECONDS - 0.5
    assert runbook()["error"] == "agent disabled"  # still the kept value
    assert ssm.reads == 1
    clock.now += 0.5
    assert "text" in runbook()
    assert ssm.reads == 2
    ssm.switch = "false"
    clock.now += handler.KILL_SWITCH_SECONDS
    assert runbook()["error"] == "agent disabled"  # off takes effect within ten seconds


def test_the_switch_is_read_before_the_tool_or_any_argument(ssm, s3):
    ssm.switch = "false"
    assert handler.lambda_handler({"source": "case:c001", "profile": "rm"}, context(tool="live___delete")) == {
        "error": "agent disabled", "retryable": False}


# --- test hook (Brief 9) ---------------------------------------------------------------------------

NOW = 1_797_500_000
INJECTED = {"error": "unavailable", "retryable": True}


@pytest.fixture
def wall(monkeypatch):
    now = [float(NOW)]
    monkeypatch.setattr(handler, "_time", lambda: now[0])
    return now


def test_an_active_hook_is_a_retryable_error_and_nothing_is_sent_or_stored(ssm, s3, wall, capsys):
    ssm.hook = f"retryable-until:{NOW + 900}"
    body = evidence()
    assert body == INJECTED and is_error(body)
    assert ssm.sent == [] and s3.calls == []
    line = log_lines(capsys)[-1]
    assert line["outcome"] == "unavailable" and line["fault_hook"] == "active"


def test_the_hook_is_read_on_every_call_and_ends_by_itself(ssm, s3, wall):
    ssm.hook = f"retryable-until:{NOW + 900}"
    assert evidence() == INJECTED
    assert evidence() == INJECTED
    wall[0] = NOW + 900
    assert "text" in evidence()
    assert ssm.hook_reads == 3


@pytest.mark.parametrize(
    "value",
    [
        "off", "", "on", f"retryable-until:{NOW}", f"retryable-until:{NOW - 1}", "retryable-until:",
        "retryable-until:999999999", "retryable-until:99999999999", f"retryable-until:{NOW + 900} ",
        f"retryable-until:{NOW + 900}\n", f"Retryable-Until:{NOW + 900}", "retryable-until:-999999999", None, 1,
    ],
)
def test_any_other_hook_value_is_off(ssm, s3, wall, value):
    ssm.hook = value
    assert "text" in evidence()


@pytest.mark.parametrize(
    "error",
    [
        ClientError("ParameterNotFound"),
        ClientError("AccessDeniedException"),
        type("EndpointConnectionError", (Exception,), {"__module__": "botocore.exceptions"})("no network"),
        KeyError("Parameter"),
    ],
)
def test_a_hook_read_error_is_off_and_logged(ssm, s3, wall, capsys, error):
    ssm.hook = error
    assert "text" in evidence()
    line = log_lines(capsys)[-1]
    assert line["outcome"] == "ok" and line["fault_hook_error"]


def test_the_hook_never_touches_get_runbook(ssm, s3, wall):
    ssm.hook = f"retryable-until:{NOW + 900}"
    assert "text" in runbook()
    assert ssm.hook_reads == 0


def test_the_kill_switch_and_the_input_checks_come_before_the_hook(ssm, s3, wall):
    ssm.hook = f"retryable-until:{NOW + 900}"
    assert evidence("shell")["error"] == "bad_profile"
    ssm.switch = "false"
    handler._SWITCH = None
    assert evidence() == {"error": "agent disabled", "retryable": False}
    assert ssm.hook_reads == 0


# --- SSM is asynchronous: no target, timeout (L1) --------------------------------------------------


def test_no_instance_with_the_live_tag_is_no_target_after_five_seconds(ssm, s3, clock):
    ssm.instances = {}
    assert evidence() == {"error": "no_target", "retryable": True}
    assert handler.TARGET_SECONDS <= clock.slept < handler.TARGET_SECONDS + handler.POLL_INTERVAL
    assert s3.calls == []


def test_an_instance_that_shows_up_late_is_still_used(ssm, s3, clock):
    ssm.appear_after = 3
    assert "text" in evidence()
    assert clock.slept < handler.TARGET_SECONDS


def test_a_command_not_finished_after_twenty_seconds_is_timeout(ssm, s3, clock):
    ssm.instances = {"i-0aaa1111bbbb2222c": ["InProgress"]}
    assert evidence() == {"error": "timeout", "retryable": True}
    assert handler.POLL_SECONDS <= clock.slept < handler.POLL_SECONDS + handler.POLL_INTERVAL
    assert s3.calls == []


# --- one node only: the logs of two clusters never come back as one answer ------------------------


@pytest.mark.parametrize(
    "instances",
    [
        {"i-0aaa": ["Success"], "i-0bbb": ["Success"]},
        {"i-0aaa": ["Success"], "i-0bbb": ["Pending"]},  # no timeout: waiting would not change the answer
        {"i-0aaa": ["InProgress", "Success"], "i-0bbb": [None, "Success"]},  # the second is listed later
    ],
)
def test_two_answering_nodes_are_no_target_and_nothing_is_read_or_stored(ssm, s3, clock, capsys, instances):
    ssm.instances = instances
    assert evidence() == {"error": "no_target", "retryable": True}
    assert ssm.result_reads == [] and s3.calls == []
    assert clock.slept <= handler.POLL_INTERVAL
    line = log_lines(capsys)[-1]
    assert line["outcome"] == "no_target" and line["instances"] == 2


def test_a_command_not_listed_yet_is_polled_again(ssm, s3):
    calls = {"n": 0}
    real = ssm.list_command_invocations

    def flaky(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ClientError("InvalidCommandId")
        return real(**kwargs)

    ssm.list_command_invocations = flaky
    assert "text" in evidence()


# --- AWS errors and bugs -----------------------------------------------------------------------------


@pytest.mark.parametrize("where", ["send", "list", "store"])
def test_ssm_and_s3_errors_are_unavailable_and_nothing_is_returned(ssm, s3, capsys, where):
    error = ClientError("ThrottlingException" if where != "store" else "SlowDown")
    if where == "send":
        ssm.send_error = error
    elif where == "list":
        ssm.list_error = error
    else:
        s3.error = error
    body = evidence()
    assert body == {"error": "unavailable", "retryable": True} and is_error(body)
    line = log_lines(capsys)[-1]
    assert line.get("ssm_error", line.get("s3_error")) == error.response["Error"]["Code"]


def test_any_other_exception_from_ssm_is_a_bug_and_raises(ssm, s3):
    ssm.send_error = KeyError("Command")
    with pytest.raises(KeyError):
        evidence()


def test_a_deployment_without_the_bucket_or_an_account_raises(ssm, s3, monkeypatch):
    monkeypatch.delenv("EVIDENCE_BUCKET")
    with pytest.raises(KeyError):
        runbook()
    monkeypatch.setenv("EVIDENCE_BUCKET", BUCKET)
    with pytest.raises(ValueError, match="no account"):
        handler.lambda_handler({"source": "live", "alert": "NodeFilesystemAlmostFull"},
                               SimpleNamespace(client_context=context(tool="live___get_runbook").client_context, invoked_function_arn="x"))


# --- input checks (S5) --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "event, code",
    [
        ({"source": "case:c001", "profile": "node_disk"}, "bad_source"),
        ({"source": "live ", "profile": "node_disk"}, "bad_source"),
        ({"source": "LIVE", "profile": "node_disk"}, "bad_source"),
        ({"profile": "node_disk"}, "bad_source"),
        ({"source": "live", "profile": "shell"}, "bad_profile"),
        ({"source": "live", "profile": "node_disk", "pod": "a;rm -rf /"}, "bad_pod"),
        ({"source": "live", "profile": "node_disk", "pod": "x' ; reboot ; '"}, "bad_pod"),
        ({"source": "live", "profile": "node_disk", "command": "reboot"}, "bad_input"),
    ],
)
def test_bad_input_never_reaches_ssm(ssm, s3, event, code):
    assert handler.lambda_handler(event, context())["error"] == code
    assert ssm.sent == [] and s3.calls == []


@pytest.mark.parametrize("tool", ["cases___get_evidence", "live___run_command", "live_get_evidence", None])
def test_a_tool_this_function_does_not_serve_is_unknown_tool(ssm, s3, tool):
    ctx = context(tool=tool) if tool else SimpleNamespace(client_context=None, invoked_function_arn=FUNCTION_ARN)
    assert handler.lambda_handler({"source": "live", "profile": "node_disk"}, ctx)["error"] == "unknown_tool"
    assert ssm.sent == []


def test_the_function_serves_exactly_the_tools_of_the_schema():
    assert set(handler.HANDLERS) == set(common.tool_schemas(handler.HANDLERS))


# --- the log line -------------------------------------------------------------------------------------


def test_the_log_line_names_the_command_but_never_holds_the_text(ssm, s3, capsys):
    ssm.outputs["i-0aaa1111bbbb2222c"] = {"StandardOutputContent": f"key {FAKE_KEY}\n", "StandardErrorContent": ""}
    body = evidence()
    line = log_lines(capsys)[0]
    assert line == {
        "target": "live",
        "enabled": True,
        "tool": "get_evidence",
        "source": "live",
        "profile": "node_disk",
        "command_id": COMMAND_ID,
        "instances": 1,
        "outcome": "ok",
        "evidence_id": body["evidence_id"],
        "truncated": False,
        "redactions": line["redactions"],
    }
    assert FAKE_KEY not in json.dumps(line) and body["text"] not in json.dumps(line)
