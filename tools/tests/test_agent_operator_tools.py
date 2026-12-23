"""Tests of the owner's tools for the live agent: triage, stop_sessions, agent_switch, rollback_test and
killswitch_test, with a fake AWS session. No network, no profile."""

import io
import json
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import agent_switch
import agentcore_client as ac
import killswitch_test
import rollback_test
import stop_sessions
import triage

RT_ID = "rl_agent-AbCdEfGhIj"
ACCOUNT = "111122223333"
ARN = f"arn:aws:bedrock-agentcore:eu-north-1:{ACCOUNT}:runtime/{RT_ID}"


class ClientError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


def no_answer():
    """A timeout as botocore raises it: `response` is there and None."""
    error = type("ReadTimeoutError", (Exception,), {"response": None, "__module__": "botocore.exceptions"})
    return error(f"Read timeout on endpoint URL: {ARN}")


class FakeWorld:
    """The account as the tools see it: the kill switch, the runtime and the sessions."""

    def __init__(self, hashes=("h" * 64,), stop_error=None, invoke_error=None):
        self.enabled = True
        self.calls, self.stopped, self.stop_error, self.invoke_error = [], [], stop_error, invoke_error
        self.hashes = list(hashes)

    def session(self, profile_name=None, **_):
        world = self
        world.profile = profile_name

        class Session:
            def client(self, name, region_name=None):
                return {"sts": world.sts, "ssm": world.ssm, "bedrock-agentcore": world.runtime}[name]()

        return Session()

    def sts(self):
        return type("Sts", (), {"get_caller_identity": lambda self: {"Account": ACCOUNT}})()

    def ssm(self):
        world = self

        class Ssm:
            def put_parameter(self, Name, Value, Type, Overwrite):
                world.enabled = Value == "true"

            def get_parameter(self, Name):
                return {"Parameter": {"Value": "true" if world.enabled else "false", "Version": 3}}

        return Ssm()

    def runtime(self):
        world = self

        class Runtime:
            def invoke_agent_runtime(self, **kw):
                world.calls.append(kw)
                if world.invoke_error:
                    raise no_answer() if world.invoke_error == "timeout" else ClientError(world.invoke_error)
                payload = json.loads(kw["payload"])
                if payload["mode"] == "info":
                    body = {"mode": "info", "release": "2026.12.17-1",
                            "prompt_hash": world.hashes.pop(0) if len(world.hashes) > 1 else world.hashes[0]}
                else:
                    reason = None if world.enabled else "agent_disabled"
                    body = {"mode": "triage", "alert": payload["alert"], "release": "2026.12.17-1", "prompt_hash": "a" * 64,
                            "triage": {"outcome": {"violation": reason}, "reason": reason, "evidence_ids": [],
                                       "turns": 2, "stop_reason": "x"}, "tool_calls": []}
                return {"response": io.BytesIO(json.dumps(body).encode("utf-8"))}

            def stop_runtime_session(self, **kw):
                if world.stop_error:
                    raise no_answer() if world.stop_error == "timeout" else ClientError(world.stop_error)
                world.stopped.append(kw["runtimeSessionId"])

        return Runtime()


@pytest.fixture
def world():
    return FakeWorld()


def test_runtime_id_and_session_id_have_the_expected_shape():
    assert ac.runtime_id(RT_ID) == RT_ID and ac.runtime_id(None, {"RL_RUNTIME_ID": RT_ID}) == RT_ID
    for bad in ("", "rl_agent-short", "other-AbCdEfGhIj", "rl_agent-AbCdEfGhIj/../x"):
        with pytest.raises(ac.ToolError):
            ac.runtime_id(bad, {})
    sid = ac.session_id("20261217T090000Z-disk-full")
    assert sid.startswith("rl-triage-20261217T090000Z-disk-full-") and len(sid) > 33
    assert ac.session_id("x") != ac.session_id("x")
    with pytest.raises(ac.ToolError):
        ac.session_id("bad run/id")


def test_the_ledger_keeps_open_sessions_until_they_are_stopped(tmp_path):
    path = tmp_path / "sessions.jsonl"
    assert ac.ledger_open(path) == []
    ac.ledger_add({"event": "started", "session_id": "s1"}, path)
    ac.ledger_add({"event": "started", "session_id": "s2"}, path)
    ac.ledger_add({"event": "stopped", "session_id": "s1"}, path)
    assert [e["session_id"] for e in ac.ledger_open(path)] == ["s2"]


def test_stop_and_record_treats_an_unknown_session_as_stopped_and_other_errors_as_open(tmp_path):
    path = tmp_path / "l.jsonl"
    gone = FakeWorld(stop_error="ResourceNotFoundException").runtime()
    assert ac.stop_and_record(gone, ARN, "s1", path=path) is True
    denied = FakeWorld(stop_error="AccessDeniedException").runtime()
    assert ac.stop_and_record(denied, ARN, "s2", path=path) is False
    assert [json.loads(line)["session_id"] for line in path.read_text().splitlines()] == ["s1"]


def test_triage_records_the_run_and_stops_its_session(world, tmp_path):
    lines = []
    ledger = tmp_path / "sessions.jsonl"
    code = triage.main(["--alert", "disk-full", "--runtime-id", RT_ID, "--run-id", "run1"], world.session,
                       tmp_path / "results", ledger, lines.append)
    assert code == 0 and world.profile == "rl-operator"
    call = world.calls[0]
    assert call["agentRuntimeArn"] == ARN and call["qualifier"] == "live"
    assert call["runtimeSessionId"].startswith("rl-triage-run1-") and world.stopped == [call["runtimeSessionId"]]
    assert ac.ledger_open(ledger) == []
    assert sorted(p.name for p in (tmp_path / "results" / "agent" / "run1").iterdir()) == [
        "evidence.json", "meta.json", "proposal.json"]
    text = "\n".join(lines) + "".join(p.read_text() for p in (tmp_path / "results").rglob("*.json"))
    assert ACCOUNT not in text


def test_a_slow_answer_is_waited_for_and_never_asked_for_twice(monkeypatch):
    """Every attempt is another model run, and a run may take longer than botocore's 60 s."""
    from agent.limits import Limits
    from agent.model import READ_TIMEOUT_S

    seen = {}

    class Session:
        def __init__(self, **kwargs):
            seen["session"] = kwargs

        def client(self, name, **kwargs):
            seen[name] = kwargs

    # stand-ins, because python.yml has no boto3
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(Session=Session))
    monkeypatch.setitem(sys.modules, "botocore.config", SimpleNamespace(Config=lambda **kwargs: kwargs))
    session = ac.session_with_profile("p")
    session.client("sts", region_name=ac.REGION)
    session.client("bedrock-agentcore", region_name=ac.REGION)
    assert seen["session"] == {"profile_name": "p", "region_name": ac.REGION}
    assert seen["sts"] == {"region_name": ac.REGION}
    config = seen["bedrock-agentcore"]["config"]
    assert config["retries"]["total_max_attempts"] == 1
    assert config["read_timeout"] > Limits().wall_clock_s + READ_TIMEOUT_S


@pytest.mark.parametrize(("headers", "trace_id"), [
    ({"traceId": "Root=1-5759e988-bd862e3fe1be46a994272793;Parent=53995c3f42cd8ad8;Sampled=1"}, "5759e988bd862e3fe1be46a994272793"),
    ({"traceId": "1-5759e988-bd862e3fe1be46a994272793"}, "5759e988bd862e3fe1be46a994272793"),
    ({"traceParent": "00-5759e988bd862e3fe1be46a994272793-53995c3f42cd8ad8-01"}, "5759e988bd862e3fe1be46a994272793"),
    ({"traceId": "Parent=53995c3f42cd8ad8"}, None),
    ({}, None),
])
def test_the_trace_id_of_a_call_comes_beside_the_same_answer(headers, trace_id):
    body = {"mode": "info", "release": "2026.12.17-1"}
    client = SimpleNamespace(invoke_agent_runtime=lambda **kw: {"response": io.BytesIO(json.dumps(body).encode()), **headers})
    answer = ac.invoke(client, ARN, {"mode": "info"}, "s1")
    assert answer.trace_id == trace_id
    assert answer == body and json.dumps(answer) == json.dumps(body), "the other callers see what they saw before"


def test_triage_info_prints_the_release_without_a_model_call(world, tmp_path):
    lines = []
    assert triage.main(["--info", "--runtime-id", RT_ID], world.session, tmp_path, tmp_path / "l", lines.append) == 0
    assert json.loads(world.calls[0]["payload"]) == {"mode": "info"} and "2026.12.17-1" in lines[0]


def test_triage_reports_error_bodies_and_aws_errors_with_the_right_exit_code(tmp_path):
    lines = []
    bad = FakeWorld(invoke_error="AccessDeniedException")
    assert triage.main(["--alert", "disk-full", "--runtime-id", RT_ID], bad.session, tmp_path, tmp_path / "l",
                       lines.append) == 2
    assert lines[-1] == "AWS error: AccessDeniedException" and bad.stopped, "the session is stopped after an error"
    assert triage.main(["--alert", "disk-full", "--runtime-id", "nope"], bad.session, tmp_path, tmp_path / "l",
                       lines.append) == 1


def test_triage_stops_nothing_it_did_not_start_and_warns_when_a_stop_fails(tmp_path, capsys):
    stuck = FakeWorld(stop_error="ThrottlingException")
    ledger = tmp_path / "l.jsonl"
    triage.main(["--info", "--runtime-id", RT_ID], stuck.session, tmp_path, ledger, lambda *_: None)
    assert "not stopped" in capsys.readouterr().err and len(ac.ledger_open(ledger)) == 1


def test_a_stop_that_times_out_keeps_the_answer_and_leaves_the_session_open(tmp_path, capsys):
    stuck, ledger, lines = FakeWorld(stop_error="timeout"), tmp_path / "l.jsonl", []
    argv = ["--alert", "NodeFilesystemAlmostFull", "--runtime-id", RT_ID, "--run-id", "run1"]
    assert triage.main(argv, stuck.session, tmp_path, ledger, lines.append) == 0
    assert (tmp_path / "agent" / "run1" / "proposal.json").exists(), "the answer is paid for"
    assert "not stopped" in capsys.readouterr().err and [entry["run_id"] for entry in ac.ledger_open(ledger)] == ["run1"]


def test_a_call_without_an_answer_is_named_without_the_account_and_its_session_stopped(tmp_path):
    silent, lines = FakeWorld(invoke_error="timeout"), []
    argv = ["--alert", "NodeFilesystemAlmostFull", "--runtime-id", RT_ID]
    assert triage.main(argv, silent.session, tmp_path, tmp_path / "l", lines.append) == 2
    assert lines == ["AWS error: ReadTimeoutError"] and silent.stopped


def test_an_error_that_is_not_from_aws_has_no_aws_name():
    assert ac.aws_error(ClientError("ThrottlingException")) == "ThrottlingException"
    assert ac.aws_error(KeyError("x")) is None


def test_stop_sessions_stops_the_open_ones_and_marks_them(world, tmp_path):
    ledger = tmp_path / "l.jsonl"
    for sid in ("s1", "s2"):
        ac.ledger_add({"event": "started", "session_id": sid, "endpoint": "live"}, ledger)
    lines = []
    assert stop_sessions.main(["--runtime-id", RT_ID], world.session, ledger, lines.append) == 0
    assert world.stopped == ["s1", "s2"] and ac.ledger_open(ledger) == []
    assert stop_sessions.main([], world.session, ledger, lines.append) == 0 and lines[-1].startswith("no open session")


def test_agent_switch_uses_the_operator_profile(world):
    assert agent_switch.main(["off"], lambda profile_name: world.session(profile_name)) == 0
    assert world.profile == "rl-operator" and world.enabled is False
    assert agent_switch.main(["on"], lambda profile_name: world.session(profile_name)) == 0 and world.enabled is True


# --- rollback_test ---------------------------------------------------------------------------------

def test_probe_stops_at_the_first_answer_with_the_old_hash():
    hashes = iter(["c" * 64, "c" * 64, "b" * 64, "b" * 64])
    sleeps = []
    found = rollback_test.probe_until_old(lambda: {"prompt_hash": next(hashes)}, "b" * 64, 60, sleeps.append,
                                          now=lambda: datetime(2026, 12, 17, 9, 0, 6, tzinfo=timezone.utc))
    assert found["probes"] == 3 and found["first_old_version_at"] == "2026-12-17T09:00:06Z"
    assert sleeps == [2, 2] and found["prompt_hashes_seen"] == ["c" * 64, "b" * 64]


def test_a_failed_probe_is_counted_and_the_next_one_follows():
    lines, steps = [], iter([{"prompt_hash": "c" * 64}, no_answer(), ClientError("ThrottlingException"),
                             ac.ToolError("no JSON"), {"error": "starting"}, {"prompt_hash": "b" * 64}])
    clock = iter(range(0, 1000, 7))

    def probe():
        step = next(steps)
        if isinstance(step, Exception):
            raise step
        return step

    found = rollback_test.probe_until_old(probe, "b" * 64, 900, lambda s: None, out=lines.append,
                                          now=lambda: datetime(2026, 12, 17, 9, 1, next(clock) % 60, tzinfo=timezone.utc))
    assert (found["probes"], found["failed_probes"]) == (3, 3)
    assert (found["previous_answer_at"], found["first_old_version_at"]) == ("2026-12-17T09:01:07Z", "2026-12-17T09:01:14Z")
    assert "a probe failed: ReadTimeoutError" in lines and ACCOUNT not in "".join(lines)


def test_a_bug_in_a_probe_is_not_taken_for_a_failed_request():
    with pytest.raises(KeyError):
        rollback_test.probe_until_old(lambda: {}["x"], "b" * 64, 60, lambda s: None)


def test_probe_gives_up_after_the_timeout():
    ticks = iter(range(0, 1000, 5))
    with pytest.raises(rollback_test.Failure, match="did not answer"):
        rollback_test.probe_until_old(lambda: {"prompt_hash": "c" * 64}, "b" * 64, 20, lambda s: None,
                                      clock=lambda: next(ticks))


def fake_api(jobs=None):
    jobs = jobs if jobs is not None else [{"name": "apply (infra-agent)", "started_at": "2026-12-17T09:00:30Z", "steps": [
        {"name": "apply_started_at", "started_at": "2026-12-17T09:00:50Z"},
        {"name": "terraform apply (the saved plan, nothing else)", "started_at": "2026-12-17T09:00:52Z"}]}]

    def api(path):
        if "/pulls/" in path:
            return {"merged_at": "2026-12-17T09:00:00Z", "merge_commit_sha": "c" * 40}
        if "/workflows/terraform.yml/runs" in path:
            assert "head_sha=" + "c" * 40 in path
            return {"workflow_runs": [{"id": 777}]}
        return {"jobs": jobs}

    return api


def test_rollback_record_measures_from_the_apply_step_and_from_the_merge(tmp_path):
    world = FakeWorld(hashes=("c" * 64, "b" * 64))
    lines = []
    code = rollback_test.main(
        ["--pr", "23", "--from-version", "2", "--to-version", "1", "--old-prompt-hash", "b" * 64,
         "--runtime-id", RT_ID], fake_api(), world.session, tmp_path, lambda s: None, lines.append,
        tmp_path.parent / "ledger-rollback.jsonl")
    assert code == 0
    record = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert record["apply_started_at"] == "2026-12-17T09:00:52Z" and record["approved_at"] == "2026-12-17T09:00:30Z"
    assert record["probes"] == 2 and record["run_id"] == "777" and record["pr"] == 23
    assert record["rollback_seconds"] == int(
        (datetime.strptime(record["first_old_version_at"], "%Y-%m-%dT%H:%M:%SZ")
         - datetime(2026, 12, 17, 9, 0, 52)).total_seconds())
    assert record["probe_interval_seconds"] == 2 and "NTP" in record["clock_note"]
    assert len(world.stopped) == 2, "every probe is its own session and is stopped"


def test_the_times_of_the_apply_are_asked_for_again(tmp_path):
    """The old version has answered and that moment does not come back: a failed `gh` call must not lose it."""
    api, lines, sleeps, failures = fake_api(), [], [], ["TLS handshake timeout", "TLS handshake timeout"]

    def flaky(path):
        if "/actions/" in path and failures:
            raise rollback_test.Failure(failures.pop())
        return api(path)

    argv = ["--pr", "23", "--from-version", "4", "--to-version", "3", "--old-prompt-hash", "b" * 64, "--runtime-id", RT_ID]
    assert rollback_test.main(argv, flaky, FakeWorld(hashes=("c" * 64, "b" * 64)).session, tmp_path, sleeps.append,
                              lines.append, tmp_path / "l") == 0
    record = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert sleeps == [2, 15, 15] and record["failed_probes"] == 0 and record["seconds_since_previous_answer"] >= 0
    assert any("first answer with the prompt hash bbbbbbbb" in line for line in lines), "printed at once"


def test_the_answer_of_gh_is_read_as_utf_8():
    seen = {}

    def run(command, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(returncode=0, stdout='{"title": "č ”"}')

    assert rollback_test.gh_api("x", run)["title"] == "č ”" and seen["encoding"] == "utf-8"


def test_rollback_needs_a_merged_pr_and_a_started_apply(tmp_path):
    lines = []
    args = ["--pr", "23", "--from-version", "2", "--to-version", "1", "--old-prompt-hash", "b" * 64, "--runtime-id", RT_ID]
    api = lambda path: {"merged_at": None}  # noqa: E731
    assert rollback_test.main(args, api, FakeWorld().session, tmp_path, lambda s: None, lines.append, tmp_path / 'l') == 1
    assert "not merged" in lines[-1]
    no_apply = fake_api(jobs=[{"name": "plan (infra-agent)", "started_at": "x", "steps": []}])
    assert rollback_test.main(args, no_apply, FakeWorld(hashes=("b" * 64,)).session, tmp_path, lambda s: None,
                              lines.append, tmp_path / "l") == 1
    assert "apply job has not started" in lines[-1]
    assert rollback_test.main(args[:-2] + ["--old-prompt-hash", "zz"], fake_api(), FakeWorld().session, tmp_path,
                              lambda s: None, lines.append, tmp_path / "l") == 1


# --- killswitch_test -------------------------------------------------------------------------------

def test_killswitch_test_records_the_first_refused_run_and_switches_on_again(tmp_path):
    world = FakeWorld()
    lines = []
    code = killswitch_test.main(["--runtime-id", RT_ID, "--off-after", "0", "--max-runs", "5"], world.session, tmp_path,
                                lines.append, lambda s: None, tmp_path / "l")
    assert code == 0 and world.enabled is True, "the agent is on again after the test"
    record = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert record["first_refused_run"]["reason"] == "agent_disabled"
    assert record["confirm_run"]["reason"] is None and record["switch_on_code"] == 0
    assert record["off_confirmed_to_refusal_seconds"] >= 0 and "cache of up to 10 s" in record["note"]


def test_killswitch_test_switches_on_even_when_a_run_raises(tmp_path):
    boom = FakeWorld()
    boom.runtime = lambda: SimpleNamespace(invoke_agent_runtime=lambda **_: {}["bug"], stop_runtime_session=lambda **_: None)
    with pytest.raises(KeyError):
        killswitch_test.main(["--runtime-id", RT_ID, "--off-after", "0", "--max-runs", "2"], boom.session, tmp_path,
                             lambda *_: None, lambda s: None, tmp_path / "l")
    assert boom.enabled is True


def kill_switch_run(world, tmp_path, *more):
    """The test with an immediate `off`. Returns the exit code, the lines, the pauses and the record."""
    lines, sleeps = [], []
    code = killswitch_test.main(["--runtime-id", RT_ID, "--off-after", "0", *more], world.session, tmp_path,
                                lines.append, sleeps.append, tmp_path / "l")
    return code, lines, sleeps, json.loads(next(tmp_path.glob("*.json")).read_text())


def test_the_confirming_run_waits_until_the_live_tool_has_forgotten_the_old_value(tmp_path):
    code, _, sleeps, _ = kill_switch_run(FakeWorld(), tmp_path)
    assert code == 0 and sleeps == [12], "the live tool keeps a value it has read for 10 s"


def test_a_failed_call_is_a_run_with_that_reason_and_not_the_end_of_the_test(tmp_path):
    code, _, _, record = kill_switch_run(FakeWorld(invoke_error="timeout"), tmp_path, "--max-runs", "2")
    assert code == 1 and [run["reason"] for run in record["runs"]] == ["error:ReadTimeoutError"] * 2


def flaky_switch(world, value, failures):
    """The first `failures` writes of `value` get no answer."""
    original, left = world.ssm, [None] * failures

    def ssm():
        client = original()
        put = client.put_parameter

        def put_parameter(**kw):
            if kw["Value"] == value and left:
                left.pop()
                raise no_answer()
            put(**kw)

        client.put_parameter = put_parameter
        return client

    world.ssm = ssm
    return world


def test_switching_on_is_tried_again_after_a_lost_connection(tmp_path):
    world = flaky_switch(FakeWorld(), "true", 2)
    code, lines, sleeps, _ = kill_switch_run(world, tmp_path)
    assert code == 0 and world.enabled and sleeps == [5, 5, 12] and "the agent is switched on again" in lines


def test_an_agent_that_stays_off_is_said_out_loud(tmp_path):
    world = flaky_switch(FakeWorld(), "true", 99)
    code, lines, _, record = kill_switch_run(world, tmp_path)
    assert code == 1 and not world.enabled and record["switch_on_code"] == 2
    assert any("THE AGENT IS STILL OFF" in line for line in lines) and ACCOUNT not in "".join(lines)


def test_a_second_ctrl_c_does_not_stop_the_switching_on():
    world, presses = FakeWorld(), [KeyboardInterrupt()]
    world.enabled = False
    session, lines = flaky_switch(world, "true", 1).session(), []

    def sleep(_):
        if presses:
            raise presses.pop()

    assert killswitch_test.switch_on(session, lines.append, sleep) == 0 and world.enabled


def test_without_off_there_is_nothing_to_measure_and_no_more_runs(tmp_path):
    world = flaky_switch(FakeWorld(), "false", 99)
    code, lines, _, record = kill_switch_run(world, tmp_path, "--max-runs", "500")
    assert code == 1 and len(record["runs"]) < 500 and "confirmed_at" not in record["off"]
    assert any("`off` failed" in line for line in lines) and world.enabled


def test_killswitch_test_fails_when_nothing_is_refused(tmp_path):
    world = FakeWorld()
    # the agent keeps answering although the switch is off: the live tool is not enforcing it
    original = world.runtime

    def always_on():
        client = original()
        real = client.invoke_agent_runtime

        def invoke(**kw):
            world.enabled, was = True, world.enabled
            try:
                return real(**kw)
            finally:
                world.enabled = was
        client.invoke_agent_runtime = invoke
        return client

    world.runtime = always_on
    lines = []
    code = killswitch_test.main(["--runtime-id", RT_ID, "--off-after", "0", "--max-runs", "2"], world.session, tmp_path,
                                lines.append, lambda s: None, tmp_path / "l")
    assert code == 1 and any("no run was refused" in line for line in lines)


def test_killswitch_test_never_writes_off_after_the_runs_ended(tmp_path):
    world = FakeWorld()
    code = killswitch_test.main(["--runtime-id", RT_ID, "--off-after", "1000", "--max-runs", "1"], world.session,
                                tmp_path, lambda *_: None, lambda s: None, tmp_path / "l")
    assert code == 1 and world.enabled is True
    assert json.loads(next(tmp_path.glob("*.json")).read_text())["off"] == {}


def test_a_runtime_error_text_is_masked_in_the_kill_switch_record():
    text = killswitch_test.reason_of({"error": f"denied on arn:aws:bedrock-agentcore:eu-north-1:{ACCOUNT}:runtime/x"})
    assert ACCOUNT not in text and text.startswith("error:")


def test_a_call_on_the_default_endpoint_leaves_no_ledger_line(world, tmp_path):
    ledger = tmp_path / "l.jsonl"
    triage.main(["--info", "--runtime-id", RT_ID, "--endpoint", "DEFAULT"], world.session, tmp_path, ledger,
                lambda *_: None)
    assert world.calls[0]["qualifier"] == "DEFAULT" and not ledger.exists() and world.stopped == []
