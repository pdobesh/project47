"""tools/kill_switch.py with a stubbed boto3 session: no AWS (decision K1)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("kill_switch_tool", REPO / "tools" / "kill_switch.py")
ks = importlib.util.module_from_spec(SPEC)
sys.modules["kill_switch_tool"] = ks
SPEC.loader.exec_module(ks)


class ClientError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": "stub"}}


class FakeSSM:
    def __init__(self, value: str = "true", reads_back: str | None = None, error: Exception | None = None):
        self.value = value
        self.version = 1
        self.reads_back = reads_back
        self.error = error
        self.puts: list[dict] = []

    def put_parameter(self, **kwargs):
        if self.error is not None:
            raise self.error
        self.puts.append(kwargs)
        self.value = kwargs["Value"]
        self.version += 1
        return {"Version": self.version, "Tier": "Standard"}

    def get_parameter(self, **kwargs):
        assert kwargs == {"Name": "/rl/agent/enabled"}
        if self.error is not None:
            raise self.error
        return {"Parameter": {"Name": kwargs["Name"], "Value": self.reads_back or self.value, "Version": self.version}}


class FakeSession:
    def __init__(self, ssm: FakeSSM):
        self.ssm = ssm
        self.profile = None

    def __call__(self, profile_name: str):
        self.profile = profile_name
        return self

    def client(self, service: str, region_name: str):
        assert (service, region_name) == ("ssm", "eu-north-1")
        return self.ssm


def run(argv: list[str], ssm: FakeSSM, capsys) -> tuple[int, str, FakeSession]:
    session = FakeSession(ssm)
    code = ks.main(argv, session_factory=session)
    return code, capsys.readouterr().out, session


@pytest.mark.parametrize("action, value", [("off", "false"), ("on", "true")])
def test_on_and_off_write_true_or_false_and_read_it_back(capsys, action, value):
    ssm = FakeSSM(value="false" if action == "on" else "true")
    code, out, session = run([action], ssm, capsys)
    assert code == 0
    assert ssm.puts == [{"Name": "/rl/agent/enabled", "Value": value, "Type": "String", "Overwrite": True}]
    assert f"/rl/agent/enabled = {value} (version 2): the live tool is {action}" in out
    assert "within 10 seconds" in out
    assert session.profile == "rl-apply"


def test_status_only_reads_with_the_named_profile(capsys):
    ssm = FakeSSM(value="false")
    code, out, session = run(["status", "--profile", "default"], ssm, capsys)
    assert code == 0 and ssm.puts == [] and session.profile == "default"
    assert "the live tool is off" in out


def test_a_value_that_does_not_read_back_fails(capsys):
    code, out, _ = run(["off"], FakeSSM(reads_back="true"), capsys)
    assert code == 1 and "not 'false'" in out


def test_an_aws_error_is_reported_with_its_code(capsys):
    code, out, _ = run(["off"], FakeSSM(error=ClientError("AccessDeniedException")), capsys)
    assert code == 2 and "AccessDeniedException" in out


def test_any_other_error_is_a_bug_and_raises(capsys):
    with pytest.raises(KeyError):
        run(["status"], FakeSSM(error=KeyError("Parameter")), capsys)


def test_an_unknown_action_is_refused(capsys):
    with pytest.raises(SystemExit):
        ks.main(["toggle"], session_factory=FakeSession(FakeSSM()))


def test_the_cache_it_prints_is_the_functions():
    from gateway.functions.live import handler

    assert ks.CACHE_SECONDS == handler.KILL_SWITCH_SECONDS
    assert ks.PARAMETER == handler.KILL_SWITCH
