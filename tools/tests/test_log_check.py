"""Tests of tools/log_check.py with a fake AWS session. No network, no profile."""

import inspect
import io
import json
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import quote, quote_plus

import pytest

import log_check as lc
from rl_common.texthash import file_sha256

ACCOUNT = "111122223333"
RUN = "20261223T100000Z-NodeFilesystemAlmostFull"
SID = f"rl-triage-{RUN}-{'ab' * 16}"
TRACE = "c" * 32
KEY = "d" * 64
EVIDENCE = "/dev/nvme9n9 xfs 77G 76G 1.0G 99% /srv/only-in-this-evidence"
SUMMARY = "The volume under /srv is full because a deleted file is held open."
RELEASE = "2026.12.23-6"
HASH = file_sha256(lc.ac.REPO / lc.PROMPT_FILE)
RUNTIME = "/aws/bedrock-agentcore/runtimes/rl_agent-AbCdEfGhIj-live"
GATEWAY = "/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/rl-tools-live"
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
# The names of agent/telemetry.py that the tool uses: OpenTelemetry is not in requirements-ci.txt.
TELEMETRY = SimpleNamespace(SPAN_ATTRIBUTES=frozenset({"session.id"}), SPAN_NAME=re.compile("chat"), OTHER="other")


class ClientError(Exception):
    def __init__(self, code):
        super().__init__(f"{code} for {ACCOUNT}")
        self.response = {"Error": {"Code": code}}


def span(name="chat", **attributes):
    return {"name": name, "traceId": TRACE,
            "attributes": {"session.id": SID, lc.RELEASE: RELEASE, lc.PROMPT_HASH: HASH, **attributes}}


class World:
    """The logs, the bucket and the metrics after one good run."""

    def __init__(self):
        self.spans = [span(), {"name": "AgentCore.Gateway.InvokeTool", "traceId": TRACE}]
        self.line = {"tokens_total": 6134, "tool_errors": 0, "escalated": False, "limit": None, "agent_version": RELEASE}
        self.logs = {
            RUNTIME: [f"session {SID}", json.dumps(self.line)],
            GATEWAY: [json.dumps({"trace_id": TRACE})],  # as from step 13 on: no body, so no session ID
            "/aws/lambda/rl-tool-live": ["{}"],
            "/aws/lambda/something-else": ["{}"],
        }
        self.metrics = {"tokens_total": [6134.0], "tool_errors": [0.0], "escalated": []}
        self.objects = {f"live/{KEY}.txt": EVIDENCE}
        self.error = None
        self.invocation_logging = {}
        self.periods = {}
        self.unreadable = set()

    def session(self, profile_name, region_name):
        self.profile = profile_name
        return SimpleNamespace(client=lambda name: self)

    def get_caller_identity(self):
        return {"Account": ACCOUNT}

    def get_paginator(self, name):
        logs = {**self.logs, lc.SPANS: [json.dumps(s) for s in self.spans]}

        def paginate(logGroupName=None, startTime=None, endTime=None):
            if self.error:
                raise self.error
            if name == "describe_log_groups":
                return [{"logGroups": [{"logGroupName": group}]} for group in logs]
            if logGroupName in self.unreadable:
                raise ClientError("InvalidOperationException")
            self.periods.setdefault(logGroupName, []).append((startTime, endTime))
            return [{"events": [{"message": message}]} for message in logs[logGroupName]]

        return SimpleNamespace(paginate=paginate)

    def get_model_invocation_logging_configuration(self):
        return self.invocation_logging

    def get_object(self, Bucket, Key, ExpectedBucketOwner):
        if Key not in self.objects:
            raise ClientError("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[Key].encode())}

    def get_metric_statistics(self, MetricName, **_):
        return {"Datapoints": [{"Sum": value} for value in self.metrics[MetricName]]}


@pytest.fixture(autouse=True)
def no_git(monkeypatch):
    """The prompts of the history are not needed here, and Git is slow on a loaded computer."""
    def run(command, **_):
        raise OSError("no Git in this test")

    monkeypatch.setattr(lc.subprocess, "run", run)


@pytest.fixture
def world():
    return World()


@pytest.fixture
def check(world, tmp_path):
    """Run the tool on the recorded run; returns the exit code and the output."""
    folder = tmp_path / RUN
    folder.mkdir()
    files = {
        "evidence": {"alert": "NodeFilesystemAlmostFull", "evidence_ids": [KEY],
                     "tool_calls": [{"tool": "get_evidence", "arguments": {"source": "live"}}]},
        "proposal": {"final": {"root_cause": "disk_full"}, "raw_proposal": {"summary": SUMMARY}},
        "meta": {"release": RELEASE, "prompt_hash": HASH},
    }
    for name, data in files.items():
        (folder / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
    events = [{"event": "started", "run_id": RUN, "session_id": SID, "at": "2026-12-23T10:00:00Z"},
              {"event": "stopped", "session_id": SID, "at": "2026-12-23T10:00:20Z"}]
    (tmp_path / "sessions.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")

    def run(run_id=RUN, *more, now=NOW):
        lines = []
        code = lc.main([run_id, *more], world.session, TELEMETRY, tmp_path, now, lines.append)
        return code, "\n".join(lines)

    return run


def test_a_good_run_is_as_decided(check, world):
    code, text = check()
    assert (code, text.splitlines()[-1]) == (0, "RESULT: as decided"), text
    assert world.profile == "default"
    assert "/aws/lambda/something-else: 1 events" in text  # every log group is searched


@pytest.mark.parametrize("kind, leak", [
    ("evidence", EVIDENCE), ("answer", SUMMARY),
    ("prompt", max((lc.ac.REPO / "agent/prompts/system.md").read_text(encoding="utf-8").splitlines(), key=len)),
    ("runbooks", max((lc.ac.REPO / "gateway/runbooks/kube-pod-oom-killed.md").read_text(encoding="utf-8").splitlines(), key=len)),
])
def test_a_leak_is_found_and_not_quoted(check, world, kind, leak):
    world.logs[RUNTIME].append(json.dumps({"body": json.dumps({"text": f"first line\n{leak}"})}))
    code, text = check()
    assert code == 1
    assert re.search(rf"WRONG: {RUNTIME} holds forbidden text: .*{kind} \d", text)
    assert leak not in text


@pytest.mark.parametrize("group", [RUNTIME, GATEWAY])
def test_no_control_is_not_proven(check, world, group):
    world.logs[group] = [json.dumps(world.line)]
    code, text = check()
    assert code == 2
    assert "the search proves nothing" in text


def test_no_span_of_the_session_is_not_proven(check, world):
    world.spans = []
    assert check()[0] == 2


def test_evidence_that_cannot_be_read_is_not_proven(check, world):
    world.objects = {}
    code, text = check()
    assert code == 2
    assert "NoSuchKey" in text


@pytest.mark.parametrize("bad, message", [
    (span("chat about a secret"), "1 span names"),
    (span(**{"gen_ai.input.messages": "x"}), "gen_ai.input.messages"),
    (span(**{lc.RELEASE: "other"}), "the release on the spans"),
    (span(**{lc.PROMPT_HASH: "other"}), "the prompt_hash on the spans"),
    ({**span(), "events": [{"name": "x"}]}, "1 spans of the agent have events"),
    ({**span(), "links": [{"spanId": "x"}]}, "1 spans of the agent have links"),
    ({"name": "chat", "traceId": TRACE}, "nor stamped by the agent's filter"),
])
def test_a_span_that_is_not_as_decided(check, world, bad, message):
    world.spans.append(bad)
    code, text = check()
    assert code == 1
    assert message in text
    assert "about a secret" not in text


def test_two_run_lines_are_wrong(check, world):
    world.logs[RUNTIME].append(json.dumps(world.line))
    code, text = check()
    assert code == 1
    assert "2 run lines" in text


def test_a_missing_metric_is_not_proven(check, world):
    world.metrics["tokens_total"] = []
    code, text = check()
    assert code == 2
    assert "tokens_total has no data" in text


def test_escalated_needs_data_only_after_an_escalation():
    sums = {"tokens_total": [1.0], "tool_errors": [0.0], "escalated": []}
    for escalated, code in ((False, 0), (True, 2)):
        found = lc.Findings()
        lc.check_metrics(sums, {"escalated": escalated}, found)
        assert found.code() == code


def test_wrong_wins_over_not_proven():
    assert lc.Findings(["a"], ["b"]).code() == 1


def test_an_aws_error_and_an_unknown_run_are_not_proven(check, world):
    assert check("20261223T110000Z-Other")[0] == 2
    world.error = ClientError("AccessDeniedException")
    code, text = check()
    assert (code, text.splitlines()[-1]) == (2, "NOT PROVEN: AWS error AccessDeniedException")


def test_the_output_is_masked(check, world):
    world.logs[f"/aws/vendedlogs/rl-tools-cases-abcdefghij/{ACCOUNT}"] = []
    text = check()[1]
    assert "rl-tools-cases-<suffix>/<account-id>" in text
    assert ACCOUNT not in text


def test_a_phrase_of_the_tool_descriptions_counts_only_outside_the_gateway_log():
    phrase = "read one evidence profile of the lab node"
    forbidden = {"runbooks": lc.pieces(phrase)}
    for group, code in ((GATEWAY, 0), (RUNTIME, 1)):
        found = lc.Findings()
        lc.check_groups({group: [phrase]}, set(), forbidden, phrase, found)
        assert bool(found.wrong) == bool(code)


def test_the_search_time_stays_between_the_sessions_around_it():
    def events(sid, start, stop):
        return [{"event": "started", "run_id": sid, "session_id": sid, "at": f"2026-12-23T{start}Z"},
                {"event": "stopped", "session_id": sid, "at": f"2026-12-23T{stop}Z"}]

    ledger = events("a", "10:00:00", "10:00:20") + events("b", "10:00:30", "10:00:50") + events("c", "10:02:00", "10:02:20")
    middle, last = lc.find_session(ledger, "b", NOW), lc.find_session(ledger, "c", NOW)
    assert f"{middle.begin:%H:%M:%S} {middle.end:%H:%M:%S}" == "10:00:21 10:01:59"
    assert f"{last.begin:%H:%M:%S} {last.end:%H:%M:%S}" == "10:01:00 10:12:20"


@pytest.mark.parametrize("times", [0, 1, 2])
def test_plain_undoes_json_however_often_the_text_was_encoded(times):
    raw = 'He said "no" –\tthen\nleft'
    text = raw
    for _ in range(times):
        text = json.dumps(text)[1:-1]
    assert lc.plain(text) == 'he said "no" – then left'


def test_the_names_used_of_the_telemetry_module_exist():
    pytest.importorskip("opentelemetry.sdk", reason="the agent packages are not in requirements-ci.txt")
    from agent import telemetry

    assert "session.id" in telemetry.SPAN_ATTRIBUTES
    assert telemetry.SPAN_NAME.fullmatch("chat") and telemetry.OTHER
    stamp = inspect.getsource(telemetry.install)
    assert f'"{lc.RELEASE}"' in stamp and f'"{lc.PROMPT_HASH}"' in stamp
    assert all(f'"{name}"' in inspect.getsource(telemetry.log_run) for name in lc.RUN_LINE)


@pytest.mark.parametrize("group", ["/aws/lambda/something-else", "/aws/application-signals/data"])
def test_every_log_group_is_searched(check, world, group):
    world.logs[group] = [EVIDENCE]
    code, text = check()
    assert code == 1
    assert f"{group} holds forbidden text: evidence" in text


def test_before_the_logs_can_be_complete_it_is_not_proven(check):
    code, text = check(now=datetime(2026, 12, 23, 10, 5, tzinfo=timezone.utc))
    assert code == 2
    assert "run this again after 10:10:20 UTC" in text


def test_a_run_without_evidence_is_not_proven(check, tmp_path):
    record = {"alert": "NodeFilesystemAlmostFull", "evidence_ids": [],
              "tool_calls": [{"tool": "get_evidence", "error": "no_target"}]}
    (tmp_path / RUN / "evidence.json").write_text(json.dumps(record), encoding="utf-8")
    code, text = check()
    assert code == 2
    assert "read no evidence" in text


def test_a_prompt_that_is_unknown_is_not_proven(check, world, tmp_path):
    (tmp_path / RUN / "meta.json").write_text(json.dumps({"release": RELEASE, "prompt_hash": "0" * 64}), encoding="utf-8")
    world.spans = [span(**{lc.PROMPT_HASH: "0" * 64})]
    code, text = check()
    assert code == 2
    assert "neither in this checkout nor in its history" in text


@pytest.mark.parametrize("leak", ["CANARY-EVIDENCE", "<thinking> hm", r"\u003cthinking\u003e", "my own mark 42"])
def test_a_marker_is_found(check, world, leak):
    world.logs[RUNTIME].append(leak)
    code, text = check(RUN, "--canary", "my own mark 42")
    assert code == 1
    assert "marker 1" in text
    assert "my own mark" not in text


def test_model_invocation_logging_and_a_body_in_the_live_gateway_log_are_wrong(check, world):
    world.invocation_logging = {"loggingConfig": {"textDataDeliveryEnabled": True}}
    world.logs[GATEWAY].append(json.dumps({"trace_id": TRACE, "body": {}}))
    code, text = check()
    assert code == 1
    assert "invocation logging is on" in text
    assert "has a message body" in text


def test_a_silent_tool_function_and_an_unreadable_group_are_not_proven(check, world):
    world.logs["/aws/lambda/rl-tool-live"] = []
    world.unreadable = {"/aws/lambda/something-else"}
    code, text = check()
    assert code == 2
    assert "rl-tool-live has no event" in text
    assert "something-else could not be read (InvalidOperationException)" in text


def test_a_text_from_a_log_is_not_shown(check, world):
    world.logs[RUNTIME] = [f"session {SID}", json.dumps({**world.line, "limit": "a sentence of the model"})]
    assert "a sentence of the model" not in check()[1]


def test_an_unexpected_error_shows_its_type_only(check, world):
    world.error = KeyError(EVIDENCE)
    code, text = check()
    assert (code, text.splitlines()[-1]) == (2, "NOT PROVEN: the check failed with KeyError")


def test_a_masked_record_is_found_in_an_unmasked_log():
    raw = "The kubelet of ip-10-0-1-23 reports pressure on the volume."
    forbidden = {"answer": lc.pieces(lc.mask_record(raw))}
    assert lc.mask_record(raw) != raw
    found = lc.Findings()
    lc.check_groups({RUNTIME: [raw]}, set(), forbidden, "", found)
    assert any("answer" in text for text in found.wrong)


def test_a_runbook_in_the_cases_gateway_log_is_no_finding():
    phrase = "delete the old files only after the owner agreed"
    cases = GATEWAY.replace("live", "cases")
    found = lc.Findings()
    lc.check_groups({cases: [phrase]}, set(), {"runbooks": lc.pieces(phrase)}, "", found)
    assert not found.wrong


def test_the_text_search_is_not_cut_at_the_next_session(check, world, tmp_path):
    later = {"event": "started", "run_id": "x", "session_id": "x", "at": "2026-12-23T10:01:00Z"}
    with (tmp_path / "sessions.jsonl").open("a", encoding="utf-8") as ledger:
        ledger.write("\n" + json.dumps(later))
    check()
    wide, cut = world.periods[RUNTIME]
    assert wide[1] > cut[1]


def test_the_end_of_a_long_line_is_a_piece():
    line = "".join(chr(ord("a") + i % 26) for i in range(45))
    assert line[-32:] in lc.pieces(line)


def test_an_older_prompt_of_the_history_is_searched(monkeypatch):
    def run(command, **_):  # a fake Git: CI has a shallow checkout
        return SimpleNamespace(stdout=b"abc123\n" if "log" in command else b"an older prompt")

    monkeypatch.setattr(lc.subprocess, "run", run)
    assert lc.prompts(lc.ac.REPO) == [(lc.ac.REPO / lc.PROMPT_FILE).read_text(encoding="utf-8"), "an older prompt"]


@pytest.mark.parametrize("encode", [quote, quote_plus, lambda text: quote(text, safe="")])
def test_url_encoded_text_is_found(check, world, encode):
    world.logs[RUNTIME].append(f"GET /x?q={encode(EVIDENCE)}&m={encode('<thinking>')}")
    code, text = check()
    assert code == 1
    assert re.search(rf"WRONG: {RUNTIME} holds forbidden text: .*evidence \d.*marker 1", text)
    assert "only-in-this" not in text


def test_a_plus_stays_a_plus_after_quote():
    line = "fake a+b text with a space in it"
    found = lc.Findings()
    lc.check_groups({RUNTIME: [quote(line)]}, set(), {"evidence": lc.pieces(line)}, "", found)
    assert any("evidence" in text for text in found.wrong)


@pytest.mark.parametrize("block", [
    "fake-unit-a  failed\nfake-unit-b  failed\n\nfake-unit-c  active",
    "- first fake item\n- second fake item\n- third fake item",
])
def test_short_lines_in_a_row_are_found(check, world, block):
    world.objects[f"live/{KEY}.txt"] = f"a fake header line that is long enough\n{block}"
    world.logs[RUNTIME].append(json.dumps({"text": block}))
    code, text = check()
    assert code == 1
    assert f"{RUNTIME} holds forbidden text: evidence" in text
    assert "fake" not in text


def test_a_short_line_alone_or_a_short_run_is_no_piece():
    long = "a fake line that is long enough to search"
    assert lc.pieces(f"short one\n{long}\nshort two") == lc.pieces(long)
    assert lc.pieces("ab\ncd\nef") == set()
