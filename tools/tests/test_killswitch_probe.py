"""tools/killswitch_probe.py: a fake Lambda runs the real live handler, so the client context the probe
builds is read by the same code the gateway's calls go through. No AWS, no waiting."""

from __future__ import annotations

import base64
import datetime as dt
import io
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from gateway.functions import common
from gateway.functions.live import handler
from tools import killswitch_probe as probe

ACCOUNT = "111122223333"
CALLER = f"arn:aws:sts::{ACCOUNT}:assumed-role/admin/botocore-session-1"
NOW = dt.datetime(2026, 12, 18, 15, 0, 0, tzinfo=dt.timezone.utc)


class AwsFailure(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": code}}


class HandlerSSM:
    """The parameter as the function reads it."""

    def __init__(self, value: str):
        self.value = value

    def get_parameter(self, Name):
        assert Name == probe.PARAMETER
        return {"Parameter": {"Value": self.value}}

    def send_command(self, **_):
        raise AwsFailure("InvalidInstanceId")  # no lab node: the function answers an error body


class FakeS3:
    def __init__(self):
        self.keys: list[str] = []

    def put_object(self, **kwargs):
        self.keys.append(kwargs["Key"])
        return {}


class FakeLambda:
    """Invoke decodes the client context like the Lambda runtime and calls the real handler."""

    def __init__(self, function_error: str | None = None):
        self.calls: list[dict] = []
        self.function_error = function_error

    def invoke(self, FunctionName, InvocationType, ClientContext, Payload):
        assert FunctionName == "rl-tool-live" and InvocationType == "RequestResponse"
        custom = json.loads(base64.b64decode(ClientContext))["custom"]
        self.calls.append({"tool": custom[probe.TOOL_NAME_KEY], "arguments": json.loads(Payload)})
        context = SimpleNamespace(client_context=SimpleNamespace(custom=custom),
                                  invoked_function_arn=f"arn:aws:lambda:eu-north-1:{ACCOUNT}:function:rl-tool-live")
        answer = handler.lambda_handler(json.loads(Payload), context)
        response = {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(answer).encode())}
        if self.function_error:
            response["FunctionError"] = self.function_error
        return response


class ProbeSSM:
    """The parameter as the probe reads it, with its version and change time."""

    def __init__(self, value: str, changed: dt.datetime):
        self.value, self.changed = value, changed

    def get_parameter(self, Name):
        return {"Parameter": {"Value": self.value, "Version": 7, "LastModifiedDate": self.changed}}


class FakeSession:
    def __init__(self, value: str, changed: dt.datetime = NOW - dt.timedelta(seconds=60), lam: FakeLambda | None = None):
        self.lam = lam or FakeLambda()
        self.clients = {"sts": SimpleNamespace(get_caller_identity=lambda: {"Account": ACCOUNT, "Arn": CALLER}),
                        "ssm": ProbeSSM(value, changed), "lambda": self.lam}

    def client(self, name, region_name=None):
        assert region_name == probe.REGION
        return self.clients[name]


@pytest.fixture
def live(monkeypatch, tmp_path):
    """The live handler with the parameter value of the test, a fake S3 and the runbook map."""
    import build_runbook_map  # tools/ is on the path through conftest or the repository root

    path = tmp_path / "runbook_map.json"
    path.write_text(build_runbook_map.render(build_runbook_map.build()), encoding="utf-8")
    monkeypatch.setattr(common, "RUNBOOK_MAP_PATH", path)
    monkeypatch.setattr(common, "_RUNBOOKS", None)
    monkeypatch.setattr(handler, "_SWITCH", None)
    s3 = FakeS3()
    monkeypatch.setattr(handler, "_S3", s3)
    monkeypatch.setenv("EVIDENCE_BUCKET", f"rl-evidence-{ACCOUNT}-eu-north-1")

    def set_value(value: str) -> FakeS3:
        monkeypatch.setattr(handler, "_SSM", HandlerSSM(value))
        return s3

    return set_value


@pytest.fixture(autouse=True)
def tools_on_path(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))


def quiet(*_args) -> None:
    pass


def run(session, expect, sleeps=None):
    return probe.run(session, expect, log=quiet, sleep=(sleeps.append if sleeps is not None else quiet), now=lambda: NOW)


def test_switched_off_both_tools_answer_agent_disabled(live):
    s3 = live("false")
    session = FakeSession("false")
    report = run(session, "disabled")
    assert report["summary"] == {"calls": 2, "as_expected": 2}
    assert [c["tool"] for c in session.lam.calls] == ["live___get_runbook", "live___get_evidence"]
    assert all(c["answer"] == {"error": "agent disabled", "retryable": False} for c in report["calls"])
    assert s3.keys == []  # nothing was read or stored


def test_switched_on_the_runbook_answers_with_an_evidence_id_and_no_text(live):
    s3 = live("true")
    session = FakeSession("true")
    report = run(session, "enabled")
    assert report["summary"] == {"calls": 1, "as_expected": 1}
    answer = report["calls"][0]["answer"]
    assert set(answer) == {"evidence_id", "truncated", "chars"} and re.fullmatch(r"[0-9a-f]{64}", answer["evidence_id"])
    assert s3.keys == [f"live/{answer['evidence_id']}.txt"]
    assert [c["tool"] for c in session.lam.calls] == ["live___get_runbook"]  # no command to the node


def test_the_wrong_parameter_value_means_no_call(live):
    live("true")
    session = FakeSession("true")
    report = run(session, "disabled")
    assert session.lam.calls == [] and report["summary"]["calls"] == 0
    assert probe.main(["--expect", "disabled", "--profile", "p"], session_factory=lambda **_: FakeSession("true")) == 1


def test_it_waits_out_the_function_cache_after_a_recent_change(live):
    live("false")
    sleeps: list[float] = []
    report = run(FakeSession("false", changed=NOW - dt.timedelta(seconds=4)), "disabled", sleeps)
    assert sleeps == [pytest.approx(probe.WAIT_SECONDS - 4)]
    assert probe.WAIT_SECONDS > handler.KILL_SWITCH_SECONDS
    assert report["waited_seconds"] == pytest.approx(7)
    assert run(FakeSession("false"), "disabled", sleeps := [])["waited_seconds"] == 0 and sleeps == []


def test_a_function_that_is_still_on_fails_and_gets_no_evidence_call(live):
    s3 = live("true")  # the function still sees "true": a cache longer than the probe waited
    session = FakeSession("false")
    report = run(session, "disabled")
    assert report["summary"] == {"calls": 2, "as_expected": 0}
    assert [c["tool"] for c in session.lam.calls] == ["live___get_runbook"]  # no command to the node
    assert report["calls"][1]["skipped"] and len(s3.keys) == 1  # only the runbook's evidence


def test_a_parameter_that_changes_while_waiting_means_no_call(live):
    live("false")

    class Changing(ProbeSSM):
        reads = 0

        def get_parameter(self, Name):
            Changing.reads += 1
            answer = super().get_parameter(Name)
            if Changing.reads > 1:
                answer["Parameter"] |= {"Value": "true", "Version": 8}
            return answer

    session = FakeSession("false", changed=NOW - dt.timedelta(seconds=2))
    session.clients["ssm"] = Changing("false", NOW - dt.timedelta(seconds=2))
    report = run(session, "disabled", [])
    assert session.lam.calls == [] and report["summary"]["refused"] == "parameter changed while waiting"


def test_a_function_error_fails_even_with_the_right_body(live):
    live("false")
    report = run(FakeSession("false", lam=FakeLambda(function_error="Unhandled")), "disabled")
    assert report["summary"]["as_expected"] == 0


def test_an_aws_error_exits_2_and_a_bug_is_raised(live, capsys):
    class Refused(FakeLambda):
        def invoke(self, **_):
            raise AwsFailure("AccessDeniedException")

    live("false")
    factory = lambda **_: FakeSession("false", lam=Refused())  # noqa: E731
    assert probe.main(["--expect", "disabled", "--profile", "p"], session_factory=factory) == 2
    assert "AccessDeniedException" in capsys.readouterr().out

    class Broken(FakeLambda):
        def invoke(self, **_):
            raise KeyError("bug")

    with pytest.raises(KeyError):
        run(FakeSession("false", lam=Broken()), "disabled")


def test_the_saved_report_is_masked(live, tmp_path):
    live("false")
    report = probe.mask_tree(run(FakeSession("false"), "disabled"))
    path = probe.save(report, tmp_path / "out")
    text = path.read_text(encoding="utf-8")
    assert path.name == "killswitch-2026-12-18-disabled.json"
    assert ACCOUNT not in text and "arn:aws:sts::<account>:assumed-role/admin" in text
    assert json.loads(text)["parameter"]["value"] == "false"


def test_main_needs_the_profile_and_prints_the_summary(live, capsys):
    with pytest.raises(SystemExit):
        probe.main(["--expect", "disabled"])
    live("false")
    assert probe.main(["--expect", "disabled", "--profile", "p"], session_factory=lambda **_: FakeSession("false")) == 0
    assert "disabled: 2 of 2 answers as expected" in capsys.readouterr().out
