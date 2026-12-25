"""The model's responses in the record of a run: responses/turn<k>.json (PLAN.md A7)."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("strands", reason="the agent packages are not in requirements-ci.txt")

from agent import core, mcp_client, record  # noqa: E402
from agent.tests.fake_model import FakeClock, ScriptedModel, Tools, Turn, call, evidence_id, report  # noqa: E402

KEY = "AKIAIOSFODNN7EXAMPLE"  # AWS's documented example access key ID
ANSWER = {"root_cause": "disk_full_deleted_open", "confidence": 0.9, "evidence_ids": [evidence_id("disk")],
          "action_class": "runbook_step", "runbook_step": "release_deleted_open_files", "revert_commit": None,
          "summary": "Deleted files are held open."}  # fmt: skip


def run(script, **options):
    responses = []
    model = ScriptedModel(script, clock=options.get("clock"))
    triage = core.run_triage("NodeDiskFull", Tools().all(), model, "SYSTEM-CANARY", recorder=responses.append, **options)
    return triage, responses


def saved(tmp_path, triage, responses):
    answer = {"alert": "NodeDiskFull", "triage": triage.as_dict(), "tool_calls": [], "responses": responses}
    return record.write(answer, tmp_path, "run")


def test_every_response_is_kept_as_the_model_gave_it():
    read = Turn(calls=[("read_evidence", {"name": "disk"})], text="<thinking>THINKING-CANARY</thinking>")
    triage, responses = run([read, report(**ANSWER)])
    assert triage.reason is None
    assert responses[0] == {
        "output": {"message": {"role": "assistant", "content": [
            {"text": "<thinking>THINKING-CANARY</thinking>"},
            {"toolUse": {"toolUseId": "call-1-0", "name": "read_evidence", "input": {"name": "disk"}}},
        ]}},
        "stopReason": "tool_use", "usage": {"input": 100, "output": 20, "total": 120}, "metrics": {"latencyMs": 1},
    }  # fmt: skip
    assert responses[1]["output"]["message"]["content"][0]["toolUse"]["input"] == ANSWER
    assert "kubelet reports" not in json.dumps(responses) and "SYSTEM-CANARY" not in json.dumps(responses)
    assert "THINKING-CANARY" not in json.dumps(triage.as_dict())  # telemetry.log_run reads the Triage


def test_a_refused_answer_is_kept_and_not_repaired():
    wrong = ANSWER | {"confidence": "0.9"}
    triage, responses = run([call("read_evidence", {"name": "disk"}), report(**wrong), report(**wrong)])
    assert triage.reason == "structured_output"
    assert [r["output"]["message"]["content"][0]["toolUse"]["input"] for r in responses[1:]] == [wrong, wrong]


def test_a_model_call_without_a_response_leaves_none():
    def broken(index):
        if index:
            raise RuntimeError("the service quotes the prompt")
        return call("read_evidence", {"name": "disk"})

    triage, responses = run(broken)
    assert triage.reason == "model_error" and len(responses) == 1


def test_a_cancelled_run_keeps_only_what_the_model_said():
    triage, responses = run(lambda i: call("read_evidence", {"name": f"f{i}"}, seconds=40), clock=FakeClock())
    assert triage.reason == "limit_wall_clock" and len(responses) == 3
    assert "Cancelled" not in json.dumps(responses)


def test_the_files_are_masked_and_their_own_masked_form(tmp_path):
    secret = Turn(text=f"key {KEY} of 111122223333 on 10.0.12.34, password=hunter2",
                  calls=[("read_evidence", {"name": "disk", "password": "hunter3", "note": f"x {KEY}",
                                            "api_key": ["hunter4"], "node": "i-0123456789abcdef0 ip-10-0-1-23"})])  # fmt: skip
    folder = saved(tmp_path, *run([secret, report(**ANSWER)]))
    files = sorted((folder / "responses").iterdir())
    assert [path.name for path in files] == ["turn1.json", "turn2.json"]
    for path in [*files, *(folder / name for name in record.FILES)]:
        content = path.read_text(encoding="utf-8")
        for word in (KEY, "111122223333", "10.0.12.34", "hunter2", "hunter3", "hunter4", "i-0123456789abcdef0", "ip-10-0-1-23"):
            assert word not in content
        assert record.masked(json.loads(content)) == json.loads(content)
    for path in files:
        assert mcp_client.mask(path.read_text(encoding="utf-8")) == path.read_text(encoding="utf-8")


def test_a_run_without_a_response_has_no_folder_for_them(tmp_path):
    def broken(index):
        raise RuntimeError("no answer")

    folder = saved(tmp_path, *run(broken))
    assert sorted(path.name for path in folder.iterdir()) == sorted(record.FILES)


def test_the_longest_run_stays_far_below_the_payload_limit(tmp_path):
    """6 turns of 2 000 tokens, taken as 10 characters each. AgentCore allows 100 MB."""
    _, responses = run(lambda i: Turn(text="x" * 20_000, calls=[("read_evidence", {"name": f"f{i}"})]))
    assert len(responses) == 6 and len(json.dumps(responses)) < 1_000_000
