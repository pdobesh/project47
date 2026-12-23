"""agent.record: the files of a run are masked, and nothing else is written (PLAN.md A7)."""

from __future__ import annotations

import json

import pytest

from agent import record

KEY = "AKIAIOSFODNN7EXAMPLE"  # AWS's documented example access key ID


def response(**changes):
    base = {
        "mode": "triage", "alert": "NodeDiskFull", "release": "1.0.0", "prompt_hash": "a" * 64,
        "model_id": "amazon.nova-lite-v1:0", "region": "eu-north-1",
        "triage": {
            "outcome": {"final": {"action_class": "escalate"}, "violation": "schema", "detail": f"{KEY} 111122223333",
                        "raw_proposal": {"summary": f"key {KEY} in"}, "proposal": None},
            "reason": "schema", "stop_reason": "end_turn", "turns": 2, "tool_calls": 1, "malformed_tool_calls": 0,
            "input_tokens": 100, "output_tokens": 20, "total_tokens": 120, "evidence_ids": ["b" * 64],
        },
        "tool_calls": [{"tool": "get_evidence", "arguments": {"profile": "node_disk", "source": "live"}, "endpoint": "rl-tools-live-a1b2c3d4e5", "evidence_id": "b" * 64}],
    }
    return {**base, **changes}


def test_the_record_has_three_files_and_no_access_key_or_account_id(tmp_path):
    folder = record.write(response(), tmp_path, "run-1")
    assert sorted(p.name for p in folder.iterdir()) == sorted(record.FILES)
    text = "".join(p.read_text(encoding="utf-8") for p in folder.iterdir())
    assert KEY not in text and "111122223333" not in text and "a1b2c3d4e5" not in text


def test_the_record_keeps_ids_counters_and_the_release(tmp_path):
    folder = record.write(response(), tmp_path, "run-2")
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    assert meta["usage"] == {"input": 100, "output": 20, "total": 120} and meta["prompt_hash"] == "a" * 64
    evidence = json.loads((folder / "evidence.json").read_text(encoding="utf-8"))
    assert evidence["evidence_ids"] == ["b" * 64] and evidence["tool_calls"][0]["arguments"]["source"] == "live"


def test_a_saved_file_is_its_own_masked_form(tmp_path):
    folder = record.write(response(), tmp_path, "run-3")
    for path in folder.iterdir():
        data = json.loads(path.read_text(encoding="utf-8"))
        assert record.masked(data) == data


def test_a_record_is_never_overwritten(tmp_path):
    record.write(response(), tmp_path, "run-4")
    with pytest.raises(FileExistsError):
        record.write(response(), tmp_path, "run-4")


@pytest.mark.parametrize("run_id", ["", "../x", "a/b", "a b", "x" * 65, ".hidden"])
def test_a_bad_run_id_writes_nothing(tmp_path, run_id):
    with pytest.raises(ValueError):
        record.write(response(), tmp_path, run_id)
    assert list(tmp_path.iterdir()) == []


def test_an_error_body_is_not_a_run(tmp_path):
    with pytest.raises(ValueError):
        record.write({"error": "bad_alert", "retryable": False}, tmp_path, "run-5")


def test_an_ip_address_is_masked(tmp_path):
    data = response()
    data["triage"]["outcome"]["raw_proposal"] = {"summary": "node 10.0.12.34 and 203.0.113.9 are full; release 1.0.0 is fine"}
    folder = record.write(data, tmp_path, "run-ip")
    text = (folder / "proposal.json").read_text(encoding="utf-8")
    assert "10.0.12.34" not in text and "203.0.113.9" not in text and "release 1.0.0" in text


def test_an_answer_that_names_the_node_is_masked_and_the_ids_stay(tmp_path):
    evidence, prompt = "0f1e2d3c4b5a6978" * 4, "9a8b7c6d5e4f3021" * 4
    data = response(release="2026.12.23-6", prompt_hash=prompt)
    data["triage"]["evidence_ids"] = [evidence]
    data["triage"]["outcome"]["raw_proposal"] = {
        "summary": "i-0aaa1111bbbb2222c (ip-10-0-1-23.eu-north-1.compute.internal) is full", "evidence_ids": [evidence]}
    folder = record.write(data, tmp_path, "run-node")
    raw = json.loads((folder / "proposal.json").read_text(encoding="utf-8"))["raw_proposal"]
    assert raw == {"summary": "<instance-id> (<host-name>.eu-north-1.compute.internal) is full", "evidence_ids": [evidence]}
    assert json.loads((folder / "evidence.json").read_text(encoding="utf-8"))["evidence_ids"] == [evidence]
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    assert (meta["release"], meta["prompt_hash"]) == ("2026.12.23-6", prompt)
