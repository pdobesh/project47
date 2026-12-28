"""agent.runtime_app as far as Phase A8 needs it: the info mode, and nothing per run at import (A10)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("bedrock_agentcore", reason="the agent packages are not in requirements-ci.txt")

from agent import runtime_app  # noqa: E402

REPO = Path(__file__).resolve().parents[2]


def test_info_returns_the_release_data_from_the_environment(monkeypatch):
    monkeypatch.setenv("RL_RELEASE", "1.0.0+abc1234")
    monkeypatch.setenv("RL_PROMPT_HASH", "f" * 64)
    monkeypatch.setenv("RL_MODEL_ID", "amazon.nova-lite-v1:0")
    monkeypatch.delenv("RL_REGION", raising=False)
    assert runtime_app.invoke({"mode": "info"}) == {
        "mode": "info",
        "release": "1.0.0+abc1234",
        "prompt_hash": "f" * 64,
        "model_id": "amazon.nova-lite-v1:0",
        "region": None,
    }


@pytest.mark.parametrize("payload", [{}, {"mode": None}, {"mode": "SelfCheck"}, "info", None])
def test_every_other_request_is_bad_mode(payload):
    assert runtime_app.invoke(payload) == {"error": "bad_mode", "retryable": False}


def test_import_creates_no_aws_client_and_no_run_data():
    """In a fresh interpreter, with every way to an AWS client or a UUID patched to fail.

    The libraries are imported first: OpenTelemetry calls uuid4() for its own context keys when it
    is imported, which is no run data. What is checked is the import of this module, the creation
    of the app object included. The clock is not patched: BedrockAgentCoreApp() stores time.time()
    for its ping status, and that is in the V2 snapshot wherever the app is created, because the
    snapshot is taken after app.run() serves the first health check."""
    code = """
import uuid, boto3, botocore.session
import bedrock_agentcore.runtime
def refuse(*args, **kwargs):
    raise AssertionError("called at import time")
boto3.client = boto3.resource = refuse
boto3.session.Session.__init__ = refuse
botocore.session.get_session = refuse
uuid.uuid4 = uuid.uuid1 = refuse
import agent.runtime_app
print("ok")
"""
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().endswith("ok")


# --- triage mode (decisions A3, A7, A8) -------------------------------------------------------------

from agent import model as agent_model  # noqa: E402
from agent import telemetry  # noqa: E402
from agent import tools as agent_tools  # noqa: E402
from agent.tests.fake_model import ScriptedModel, call, report  # noqa: E402
from rl_common.errors import error_body  # noqa: E402
from rl_common.evidence import prepare  # noqa: E402

ENV = {
    "RL_MODEL_ID": "amazon.nova-lite-v1:0",
    "RL_REGION": "eu-north-1",
    "RL_GATEWAY_URL": "https://rl-tools-live-a1b2c3d4e5.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp",
    "RL_RELEASE": "1.0.0+abc1234",
}
EVIDENCE = "Filesystem /var 100% used; deleted but open: /var/log/app.log (4.1G) held by pid 812"


class FakeLive:
    """The live gateway: keeps what it was sent and answers with prepared evidence."""

    def __init__(self, endpoint, profile=None, kind="cases", fail=False):
        self.endpoint, self.profile, self.kind, self.fail = endpoint, profile, kind, fail
        self.sent: list[tuple[str, dict]] = []

    def __enter__(self):
        if self.fail:
            raise RuntimeError("connection refused to rl-tools-live-a1b2c3d4e5 at 111122223333")
        return self

    def __exit__(self, *exc_info):
        return None

    def call(self, tool, arguments):
        self.sent.append((tool, arguments))
        return prepare(EVIDENCE).result()


def good_report(evidence_id):
    return report(root_cause="disk_full_deleted_open", confidence=0.9, evidence_ids=[evidence_id], action_class="runbook_step",
                  runbook_step="release_deleted_open_files", revert_commit=None, summary="Deleted files are held open.")


@pytest.fixture
def live(monkeypatch):
    made = []

    def gateway(endpoint, profile=None, kind="cases"):
        made.append(FakeLive(endpoint, profile, kind))
        return made[-1]

    monkeypatch.setattr(agent_tools, "GatewayTools", gateway)
    return made


def use_model(monkeypatch, script):
    scripted = ScriptedModel(script)
    monkeypatch.setattr(agent_model, "build", lambda env: scripted)
    return scripted


def test_triage_runs_through_the_live_gateway_as_the_role_and_sets_source(monkeypatch, live):
    use_model(monkeypatch, [call("get_evidence", {"profile": "node_disk", "source": "case:c999"}), good_report(prepare(EVIDENCE).evidence_id)])
    out = runtime_app.triage("NodeFilesystemAlmostFull", ENV)
    gateway = live[0]
    assert (gateway.endpoint, gateway.profile, gateway.kind) == (ENV["RL_GATEWAY_URL"], None, "live")
    assert gateway.sent == [("get_evidence", {"profile": "node_disk", "source": "live"})]
    assert out["triage"]["outcome"]["final"]["action_class"] == "runbook_step"
    assert out["triage"]["evidence_ids"] == [prepare(EVIDENCE).evidence_id]
    assert out["tool_calls"][0]["arguments"]["source"] == "live"
    assert (out["mode"], out["alert"], out["release"]) == ("triage", "NodeFilesystemAlmostFull", "1.0.0+abc1234")


def test_the_record_holds_no_evidence_text_and_no_prompt(monkeypatch, live):
    use_model(monkeypatch, [call("get_evidence", {"profile": "node_disk"}), good_report(prepare(EVIDENCE).evidence_id)])
    text = repr(runtime_app.triage("NodeFilesystemAlmostFull", ENV))
    assert "pid 812" not in text and "You are a triage assistant" not in text


@pytest.mark.parametrize("alert", [None, 5, "", "has space", "x" * 200, "a\n"])
def test_a_bad_alert_is_refused_before_anything_is_built(monkeypatch, live, alert):
    monkeypatch.setattr(agent_model, "build", lambda env: pytest.fail("model built"))
    assert runtime_app.triage(alert, ENV) == {"error": "bad_alert", "retryable": False}
    assert live == []


@pytest.mark.parametrize("drop", ["RL_MODEL_ID", "RL_REGION", "RL_GATEWAY_URL"])
def test_a_missing_variable_is_a_config_error_and_never_a_fallback(drop):
    env = {k: v for k, v in ENV.items() if k != drop}
    assert runtime_app.triage("NodeDiskFull", env) == {"error": "config", "retryable": False}


def test_a_wrong_gateway_url_is_a_config_error(monkeypatch):
    out = runtime_app.triage("NodeDiskFull", {**ENV, "RL_GATEWAY_URL": ENV["RL_GATEWAY_URL"].replace("rl-tools-live", "rl-tools-cases")})
    assert out == {"error": "config", "retryable": False}


def test_a_gateway_that_cannot_be_reached_ends_as_escalate_with_the_type_only(monkeypatch):
    monkeypatch.setattr(agent_tools, "GatewayTools", lambda endpoint, profile=None, kind="cases": FakeLive(endpoint, profile, kind, fail=True))
    use_model(monkeypatch, [])
    out = runtime_app.triage("NodeDiskFull", ENV)
    outcome = out["triage"]["outcome"]
    assert outcome["violation"] == "gateway_error" and outcome["final"]["action_class"] == "escalate"
    assert "111122223333" not in repr(out) and "refused" not in repr(out)


def run_line(capsys):
    """The JSON line of the run (decision O3): exactly one line on stdout, five fields."""
    (line,) = capsys.readouterr().out.splitlines()
    fields = json.loads(line)
    assert list(fields) == ["tokens_total", "tool_errors", "escalated", "limit", "agent_version"]
    assert fields["agent_version"] == ENV["RL_RELEASE"] and type(fields["escalated"]) is bool
    return fields["tokens_total"], fields["tool_errors"], fields["escalated"], fields["limit"]


def test_a_run_writes_its_line_and_an_answer_that_fails_its_check_has_no_limit(monkeypatch, live, capsys):
    use_model(monkeypatch, [call("get_evidence", {"profile": "node_disk"}), good_report(prepare(EVIDENCE).evidence_id)])
    runtime_app.triage("NodeFilesystemAlmostFull", ENV)
    assert run_line(capsys) == (240, 0, False, None)
    use_model(monkeypatch, [good_report("0" * 64)])  # an evidence ID no tool returned
    assert runtime_app.triage("NodeFilesystemAlmostFull", ENV)["triage"]["reason"] == "evidence_id"
    assert run_line(capsys) == (120, 0, True, None)


def test_the_line_counts_tool_errors_and_names_what_stopped_the_run(monkeypatch, live, capsys):
    use_model(monkeypatch, [call("get_evidence", {"profile": "node_disk"})])
    monkeypatch.setattr(FakeLive, "call", lambda self, tool, arguments: error_body("agent disabled"))
    runtime_app.triage("NodeFilesystemAlmostFull", ENV)
    assert run_line(capsys) == (120, 1, True, "agent_disabled")
    use_model(monkeypatch, [call("get_evidence", {"profile": "node_disk"})])
    monkeypatch.setattr(FakeLive, "call", lambda self, tool, arguments: {"neither": "a result nor an error"})
    runtime_app.triage("NodeFilesystemAlmostFull", ENV)
    assert run_line(capsys) == (120, 1, True, "gateway_error")


def test_a_run_without_a_gateway_still_writes_its_line(monkeypatch, capsys):
    monkeypatch.setattr(agent_tools, "GatewayTools", lambda endpoint, profile=None, kind="cases": FakeLive(endpoint, profile, kind, fail=True))
    use_model(monkeypatch, [])
    runtime_app.triage("NodeDiskFull", ENV)
    assert run_line(capsys) == (0, 1, True, "gateway_error")


def test_refused_requests_and_the_info_mode_write_no_line(monkeypatch, capsys):
    runtime_app.triage("has space", ENV)
    runtime_app.triage("NodeDiskFull", {})
    runtime_app.invoke({"mode": "info"})
    assert capsys.readouterr().out == ""


def test_the_spans_are_flushed_before_the_answer_goes_back(monkeypatch):
    events = []
    monkeypatch.setattr(telemetry, "flush", lambda: events.append("flush"))
    monkeypatch.setattr(runtime_app, "triage", lambda alert, env, submit=False: events.append(alert) or {})
    runtime_app.invoke({"mode": "triage", "alert": "NodeDiskFull"})
    monkeypatch.setattr(runtime_app, "selfcheck", lambda env: pytest.fail("a bug"))
    with pytest.raises(pytest.fail.Exception):
        runtime_app.invoke({"mode": "selfcheck"})
    runtime_app.invoke({"mode": "info"})
    assert events == ["NodeDiskFull", "flush", "flush"]


def test_the_prompt_hash_does_not_depend_on_line_endings(tmp_path):
    from agent import prompts

    crlf = tmp_path / "system.md"
    crlf.write_bytes(prompts.SYSTEM_FILE.read_bytes().replace(b"\n", b"\r\n"))
    assert prompts.prompt_hash(crlf) == prompts.prompt_hash()
    assert prompts.system_prompt(crlf) == prompts.system_prompt()
