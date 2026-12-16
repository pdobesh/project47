"""bedrock.py: pacing, backoff, cleaning, recording and replay fidelity (decisions M4, R1, R2)."""

import json

import pytest

from agent import bedrock
from agent import local as agent
from agent.bedrock import LiveClient, PromptDrift, Recorder, ReplayClient, ReplayExhausted, Throttled
from agent.corpus import CASES_DIR
from agent.tests.fakes import Scripted, evidence_use, report, response

CASE = CASES_DIR / "disk-01"
EXAMPLE_KEY_ID = "AKIAIOSFODNN7EXAMPLE"
REQUEST = {"modelId": bedrock.MODEL_ID, "messages": [{"role": "user", "content": [{"text": "hi"}]}]}


class AwsError(Exception):
    """Shaped like botocore's ClientError."""

    def __init__(self, code, message=""):
        super().__init__(code)
        self.response = {"Error": {"Code": code, "Message": message}}


class Clock:
    def __init__(self):
        self.now = 100.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class Runtime:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def converse(self, **request):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def live(outcomes):
    clock = Clock()
    runtime = Runtime(outcomes)
    return LiveClient("unused", runtime=runtime, sleep=clock.sleep, clock=clock), clock, runtime


def test_request_hash_ignores_key_order():
    assert bedrock.request_sha256({"a": 1, "b": [1, 2]}) == bedrock.request_sha256({"b": [1, 2], "a": 1})
    assert bedrock.request_sha256({"a": 1}) != bedrock.request_sha256({"a": 2})


def test_calls_are_at_least_6_5_seconds_apart():
    client, clock, _ = live([response(), response()])
    client.converse(REQUEST)
    clock.now += 2.0
    client.converse(REQUEST)
    assert clock.sleeps == [pytest.approx(4.5)]


def test_throttling_backs_off_then_succeeds():
    client, clock, runtime = live([AwsError("ThrottlingException"), AwsError("ThrottlingException"), response()])
    call = client.converse(REQUEST)
    assert clock.sleeps == [1, 2] and call.throttle_retries == 2 and runtime.calls == 3


def test_capacity_errors_are_retried_like_throttling():
    client, clock, runtime = live([AwsError("ServiceUnavailableException"), AwsError("ThrottlingException"), response(report())])
    call = client.converse(REQUEST)
    assert clock.sleeps == [1, 2] and call.throttle_retries == 2 and runtime.calls == 3


def test_throttling_after_every_backoff_step_fails_the_run():
    client, clock, _ = live([AwsError("ThrottlingException")] * 7)
    with pytest.raises(Throttled):
        client.converse(REQUEST)
    assert clock.sleeps == [1, 2, 4, 8, 16, 32]


def test_other_errors_are_not_retried():
    client, clock, runtime = live([AwsError("AccessDeniedException")])
    with pytest.raises(AwsError):
        client.converse(REQUEST)
    assert clock.sleeps == [] and runtime.calls == 1


def test_responses_are_cleaned_and_redacted():
    raw = response(report(summary=f"key {EXAMPLE_KEY_ID} found"))
    raw["ResponseMetadata"] = {"RequestId": "11111111-2222-3333-4444-555555555555", "HTTPHeaders": {}}
    client, _, _ = live([raw])
    call = client.converse(REQUEST)
    assert set(call.response) == {"output", "stopReason", "usage", "metrics"}
    assert EXAMPLE_KEY_ID not in json.dumps(call.response)
    assert call.redactions == {"aws-key-id": 1} and call.latency_ms == 400


SCRIPT = [response(evidence_use("node_disk")), response(evidence_use("k8s_workload")), response(report())]


def record(tmp_path, script=SCRIPT):
    run_dir = tmp_path / "run1"
    trace = agent.run_tool_mode(Scripted(script), CASE, Recorder(run_dir))
    return run_dir, trace


def test_a_recording_replays_to_the_same_answer_twice(tmp_path):
    run_dir, recorded = record(tmp_path)
    for _ in range(2):
        replayed = agent.run_tool_mode(ReplayClient(run_dir), CASE)
        assert replayed.outcome.as_dict() == recorded.outcome.as_dict()
        assert replayed.as_dict()["steps"] == recorded.as_dict()["steps"]


def test_recording_has_one_file_per_call_without_metadata(tmp_path):
    run_dir, _ = record(tmp_path)
    files = sorted(p.name for p in run_dir.iterdir())
    assert files == ["step1.json", "step2.json", "step3.json"]
    step = json.loads((run_dir / "step1.json").read_text(encoding="utf-8"))
    assert set(step) == {"step", "request_sha256", "timestamp", "latency_ms", "throttle_retries", "redactions", "response"}
    assert "ResponseMetadata" not in step["response"]


def test_changed_prompt_fails_replay_unless_drift_is_allowed(tmp_path, monkeypatch):
    run_dir, recorded = record(tmp_path)
    monkeypatch.setattr(agent, "SYSTEM_PROMPT", agent.SYSTEM_PROMPT + "\nBe brief.")
    with pytest.raises(PromptDrift):
        agent.run_tool_mode(ReplayClient(run_dir), CASE)
    client = ReplayClient(run_dir, allow_drift=True)
    assert agent.run_tool_mode(client, CASE).outcome.final == recorded.outcome.final
    assert client.drift == [1, 2, 3]


def test_replay_runs_out_of_calls(tmp_path):
    run_dir, _ = record(tmp_path)
    (run_dir / "step3.json").unlink()
    with pytest.raises(ReplayExhausted):
        agent.run_tool_mode(ReplayClient(run_dir), CASE)


def test_cli_replays_a_single_shot_recording(tmp_path, capsys):
    run_dir = tmp_path / "single"
    agent.run_single_shot(Scripted([response(report())]), CASE, Recorder(run_dir))
    assert agent.main(["--case", "disk-01", "--single-shot", "--replay", str(run_dir)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["mode"] == "single-shot"
    assert out["outcome"]["final"] == {"root_cause": "disk_full_deleted_open", "action_class": "runbook_step"}


INVALID_TOOL_USE = "Model produced invalid sequence as part of ToolUse. Please refer to the model tool use troubleshooting guide."


@pytest.mark.parametrize("mode", ["tool", "single-shot"])
def test_model_error_ends_the_run_as_escalate_and_replays(tmp_path, mode):
    client, clock, runtime = live([AwsError("ModelErrorException", INVALID_TOOL_USE + f" {EXAMPLE_KEY_ID}")])
    trace = agent.MODES[mode](client, CASE, Recorder(tmp_path))
    assert runtime.calls == 1 and clock.sleeps == []
    assert trace.outcome.violation == "model_error" and trace.outcome.final == {"root_cause": "unknown", "action_class": "escalate"}
    assert trace.steps[0].stop_reason == "model_error" and trace.input_tokens == 0
    recorded = json.loads((tmp_path / "step1.json").read_text(encoding="utf-8"))["response"]
    assert recorded["error"]["code"] == "ModelErrorException" and EXAMPLE_KEY_ID not in json.dumps(recorded)
    again = agent.MODES[mode](ReplayClient(tmp_path), CASE)
    assert (again.outcome.violation, again.outcome.final) == (trace.outcome.violation, trace.outcome.final)


def test_model_error_after_a_tool_call_ends_the_run(tmp_path):
    client, _, runtime = live([response(evidence_use("node_disk")), AwsError("ModelErrorException", INVALID_TOOL_USE)])
    trace = agent.run_tool_mode(client, CASE)
    assert runtime.calls == 2 and trace.outcome.violation == "model_error"
