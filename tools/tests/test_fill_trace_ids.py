"""Tests of tools/fill_trace_ids.py with a fake CloudWatch Logs client."""

import json

import pytest

import agentcore_client as ac
import cost_report
import fill_trace_ids

RUN = "20261226T211131Z-disk-full"
SID = f"rl-triage-{RUN}-0123"
TRACE, OTHER = "6b302d842d05701f3b6eec4f2ef957f2", "0f" * 16
DRILL = {"scenario": "disk-full", "alert": "NodeFilesystemAlmostFull", "node": "project43",
         "fault_started_at": "2026-12-26T21:09:33Z", "alert_fired_at": "2026-12-26T21:11:09Z",
         "proposal_at": "2026-12-26T21:11:46Z", "trace_id": None}


def span(trace=TRACE, sid=SID):
    return {"message": json.dumps({"traceId": trace, "attributes": {"session.id": sid}})}


class Logs:
    def __init__(self, *pages, error=None):
        self.pages, self.error, self.calls = list(pages), error, []

    def client(self, name, **kwargs):
        assert name == "logs"
        return self

    def filter_log_events(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self.error:
            raise self.error
        page = {"events": self.pages[len(self.calls) - 1]}
        if len(self.calls) < len(self.pages):
            page["nextToken"] = str(len(self.calls))
        return page


@pytest.fixture
def drill(tmp_path):
    path = tmp_path / "agent" / RUN / "drill.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(DRILL), encoding="utf-8")
    entry = {"session_id": SID, "run_id": RUN, "mode": "triage"}
    ac.ledger_add({**entry, "event": "started", "at": "2026-12-26T21:11:31Z"}, tmp_path / "agent" / "sessions.jsonl")
    ac.ledger_add({"event": "stopped", "session_id": SID, "at": "2026-12-26T21:11:46Z"},
                  tmp_path / "agent" / "sessions.jsonl")
    return path


def run(drill, logs, *argv):
    lines = []
    code = fill_trace_ids.main(list(argv), session_factory=lambda profile: logs, results=drill.parents[2],
                               out=lines.append)
    return code, "\n".join(lines)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_one_trace_of_the_session_is_written_and_marked_as_filled_later(drill):
    logs = Logs([], [span(), span(), span(OTHER, "another session"), {"message": "text"}])
    code, text = run(drill, logs)
    assert code == 0 and f"{RUN}: trace_id {TRACE} filled later, from the spans in aws/spans" in text
    assert read(drill) == {**DRILL, "trace_id": TRACE, "trace_id_source": cost_report.FILLED_LATER}
    assert cost_report.drill_problem(read(drill), DRILL["alert"]) is None
    first, second = logs.calls
    assert first["filterPattern"] == f'"{SID}"' and second["nextToken"] == "1"
    assert first["endTime"] - first["startTime"] == (15 + 60 + 600) * 1000
    assert run(drill, Logs()) == (0, f"{RUN}: has a trace ID already")


def test_a_dry_run_writes_nothing(drill):
    before = drill.read_bytes()
    code, text = run(drill, Logs([span()]), "--dry-run")
    assert code == 0 and "would be filled later" in text and drill.read_bytes() == before


@pytest.mark.parametrize(("events", "count"), [([], 0), ([span(), span(OTHER)], 2), ([span("not-a-trace")], 0)])
def test_without_exactly_one_trace_nothing_is_written(drill, events, count):
    before = drill.read_bytes()
    assert run(drill, Logs(events)) == (1, f"{RUN}: not filled, the spans of its session name {count} traces")
    assert drill.read_bytes() == before


def test_a_run_without_a_session_and_an_unknown_run_are_named(drill):
    (drill.parents[1] / "sessions.jsonl").unlink()
    code, text = run(drill, Logs(), RUN, "no-such-run")
    assert code == 1 and f"{RUN}: not filled, its session is not in sessions.jsonl" in text
    assert "no-such-run/drill.json: missing" in text


def test_an_aws_error_is_named_by_its_code(drill):
    error = Exception("text with an ARN")
    error.response = {"Error": {"Code": "AccessDeniedException"}}
    assert run(drill, Logs(error=error)) == (1, "error: cannot read aws/spans: AccessDeniedException")
