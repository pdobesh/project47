"""agent.core with a scripted model, no AWS (PLAN.md, Session A, step A5; decisions A3 to A5).

Every limit test asserts the reason code, the escalate answer, and that no model call and no tool
call followed the limit: the scripted model fails on a call past its script (`overrun`), and the
fake tools count what they executed.
"""

from __future__ import annotations

import json

import pytest

# python.yml (Python 3.12, requirements-ci.txt) has no agent packages; agent.yml (A8) runs these on 3.13.
pytest.importorskip("strands", reason="the agent packages are not in requirements-ci.txt")

from agent import core, limits, output  # noqa: E402
from agent.tests.fake_model import FakeClock, ScriptedModel, Tools, call, calls, evidence_id, report, text  # noqa: E402
from rl_common import policy, schema  # noqa: E402

ALERT = "NodeDiskFull"
SYSTEM = "You are a triage assistant. SYSTEM-PROMPT-CANARY"


def good_report(**changes) -> dict:
    fields = {
        "root_cause": "disk_full_deleted_open",
        "confidence": 0.9,
        "evidence_ids": [evidence_id("disk")],
        "action_class": "runbook_step",
        "runbook_step": "release_deleted_open_files",
        "revert_commit": None,
        "summary": "The disk is full of deleted files that a process still holds open.",
    }
    return {**fields, **changes}


def run(script, tools=None, **kwargs):
    tools = tools or Tools()
    model = ScriptedModel(script, clock=kwargs.get("clock"))
    triage = core.run_triage(ALERT, tools.all(), model, SYSTEM, **kwargs)
    return triage, model, tools


def assert_escalated(triage, reason):
    assert triage.reason == reason
    assert triage.outcome.final == policy.ESCALATE
    assert triage.escalated
    assert triage.outcome.final["root_cause"] in schema.ROOT_CAUSES
    assert triage.outcome.final["action_class"] in schema.ACTION_CLASSES


# --- the answer ------------------------------------------------------------------------------------


def test_valid_answer_passes_schema_evidence_and_policy():
    triage, model, tools = run([call("read_evidence", {"name": "disk"}), report(**good_report())])
    assert triage.reason is None
    assert triage.outcome.final == {"root_cause": "disk_full_deleted_open", "action_class": "runbook_step"}
    proposal = triage.outcome.proposal
    assert schema.is_valid(proposal)
    assert proposal["alert"] == ALERT and proposal["schema_version"] == 2
    assert triage.evidence_ids == [evidence_id("disk")]
    assert (model.calls, tools.executed, triage.tool_calls, triage.turns) == (2, ["disk"], 1, 2)
    assert triage.total_tokens == 2 * 120


def test_cited_id_that_no_tool_returned_escalates():
    triage, _, _ = run([call("read_evidence", {"name": "disk"}), report(**good_report(evidence_ids=["0" * 64]))])
    assert_escalated(triage, "evidence_id")
    assert triage.outcome.raw_proposal["evidence_ids"] == ["0" * 64]  # kept for the record, not repaired


def test_a_commit_outside_the_pattern_may_be_corrected_once():
    """The pattern is part of the tool's schema, so a short hash is a malformed tool call: one repair turn (A5)."""
    evidence, sha = call("read_evidence", {"name": "disk"}), "0123456789" * 4
    answer = good_report(root_cause="bad_release_config", action_class="propose_pr", runbook_step=None)
    short, full = report(**answer | {"revert_commit": sha[:7]}), report(**answer | {"revert_commit": sha})
    triage, model, _ = run([evidence, short, full])
    assert triage.reason is None and triage.outcome.proposal["revert_commit"] == sha
    assert (triage.malformed_tool_calls, model.calls) == (1, 3)
    triage, _, _ = run([evidence, short, short, full])
    assert_escalated(triage, "structured_output")


def test_action_not_allowed_for_the_cause_escalates():
    answer = good_report(root_cause="oom_kill")
    triage, _, _ = run([call("read_evidence", {"name": "disk"}), report(**answer)])
    assert_escalated(triage, "policy")


def test_low_confidence_escalates():
    triage, _, _ = run([call("read_evidence", {"name": "disk"}), report(**good_report(confidence=0.5))])
    assert_escalated(triage, "low_confidence")


def test_output_model_converts_nothing():
    """confidence "0.9" as text is not turned into 0.9: the model is told, and its next answer counts."""
    script = [
        call("read_evidence", {"name": "disk"}),
        report(**good_report(confidence="0.9")),
        report(**good_report(confidence=0.8)),
    ]
    triage, model, _ = run(script)
    assert triage.reason is None
    assert triage.outcome.proposal["confidence"] == 0.8
    assert model.calls == 3


def test_answer_may_not_set_the_code_fields():
    """An answer that sets alert is rejected (extra="forbid"); the alert always comes from the code."""
    script = [call("read_evidence", {"name": "disk"}), report(**good_report(), alert="Other"), report(**good_report())]
    triage, model, _ = run(script)
    assert triage.reason is None
    assert triage.outcome.proposal["alert"] == ALERT
    assert model.calls == 3


def test_malformed_alert_is_the_callers_bug():
    with pytest.raises(ValueError):
        core.run_triage("Node Disk Full\n", [], ScriptedModel([]), SYSTEM)


def test_tool_without_a_required_field_is_refused():
    """Input that is not JSON reaches a tool as {}; without a required field it would not count as malformed."""
    from strands import tool

    @tool
    def list_alerts() -> str:
        """List the alerts."""
        return "[]"

    model = ScriptedModel([])
    with pytest.raises(ValueError, match="list_alerts"):
        core.run_triage(ALERT, [*Tools().all(), list_alerts], model, SYSTEM)
    assert model.calls == 0


# --- the limits (A5 table) -------------------------------------------------------------------------


def test_tool_call_cap_8():
    """Three different calls per turn: the 9th call is refused in turn 3, and the run ends."""
    triage, model, tools = run(lambda i: calls(*[("read_evidence", {"name": f"f{i}-{k}"}) for k in range(3)]))
    assert_escalated(triage, "limit_tool_calls")
    assert (model.calls, len(tools.executed), triage.tool_calls) == (3, 8, 8)


def test_model_turns_6():
    """One different call per turn: Strands stops before the 7th model turn."""
    triage, model, tools = run(lambda i: call("read_evidence", {"name": f"f{i}"}))
    assert_escalated(triage, "limit_turns")
    assert (model.calls, len(tools.executed), triage.turns) == (6, 6, 6)


def test_loop_detected_on_the_third_identical_call():
    triage, model, tools = run(lambda i: call("read_evidence", {"name": "same"}))
    assert_escalated(triage, "loop_detected")
    assert (model.calls, tools.executed) == (3, ["same", "same"])


def test_loop_detector_compares_canonical_json():
    script = [call("read_evidence", '{"name": "a"}'), call("read_evidence", '{ "name":"a" }'), call("read_evidence", {"name": "a"})]
    triage, model, tools = run(script)
    assert_escalated(triage, "loop_detected")
    assert len(tools.executed) == 2


def test_malformed_tool_call_gets_one_repair_then_escalates():
    triage, model, tools = run(lambda i: call("read_evidence", "{not json"))
    assert_escalated(triage, "malformed_tool_call")
    assert (model.calls, tools.executed, triage.malformed_tool_calls) == (2, [], 2)


def test_malformed_tool_call_repaired_by_the_model_is_counted():
    script = [call("read_evidence", {"file": "disk"}), call("read_evidence", {"name": "disk"}), report(**good_report())]
    triage, model, tools = run(script)
    assert triage.reason is None
    assert (triage.malformed_tool_calls, tools.executed, model.calls) == (1, ["disk"], 3)


def test_refused_answer_is_counted_and_may_be_sent_once_more():
    """What Nova Lite does: its first answer leaves a required field out (A5 wants that counted)."""
    evidence, whole = call("read_evidence", {"name": "disk"}), report(**good_report())
    part = report(**{k: v for k, v in good_report().items() if k != "revert_commit"})
    triage, model, _ = run([evidence, part, whole])
    assert triage.reason is None
    assert (triage.malformed_tool_calls, model.calls) == (1, 3)
    triage, model, _ = run([evidence, part, part, whole])
    assert_escalated(triage, "structured_output")
    assert (triage.malformed_tool_calls, model.calls) == (2, 3)


def test_text_without_an_answer_ends_on_the_structured_output_attempts():
    """The plan expected the turn limit here. Strands forces report_triage after a text-only turn, so
    a model that only writes text ends after 2 failed attempts, in the 3rd turn."""
    triage, model, tools = run(lambda i: text("Still looking."))
    assert_escalated(triage, "structured_output")
    assert (model.calls, tools.executed) == (3, [])


def test_total_tokens():
    """The token limit is checked before each turn, so it is soft: turn 2 runs, turn 3 does not."""
    triage, model, tools = run(lambda i: call("read_evidence", {"name": f"f{i}"}, input_tokens=30_000))
    assert_escalated(triage, "limit_total_tokens")
    assert (model.calls, len(tools.executed)) == (2, 2)
    assert triage.total_tokens > limits.Limits().total_tokens


def test_wall_clock_from_the_injected_clock():
    """Each model call takes 40 s. The third call ends at 120 s: its tool call is refused, no 4th call."""
    clock = FakeClock()
    triage, model, tools = run(lambda i: call("read_evidence", {"name": f"f{i}"}, seconds=40), clock=clock)
    assert_escalated(triage, "limit_wall_clock")
    assert (model.calls, len(tools.executed)) == (3, 2)


def test_wall_clock_timer_is_started_with_the_limit():
    started = []

    class FiresAtOnce:
        def __init__(self, seconds, function, args):
            started.append(seconds)
            self.function, self.args, self.daemon = function, args, False

        def start(self):
            self.function(*self.args)

        def cancel(self):
            pass

    triage, model, tools = run(lambda i: call("read_evidence", {"name": f"f{i}"}), timer=FiresAtOnce)
    assert started == [90.0]
    assert_escalated(triage, "limit_wall_clock")
    assert (model.calls, tools.executed) == (0, [])


def test_tool_answer_agent_disabled():
    triage, model, tools = run(lambda i: call("read_evidence", {"name": f"f{i}"}), tools=Tools(disabled=True))
    assert_escalated(triage, "agent_disabled")
    assert (model.calls, len(tools.executed)) == (1, 1)


def test_unknown_tool():
    triage, model, tools = run(lambda i: call("run_shell", {"command": "rm -rf /"}))
    assert_escalated(triage, "unknown_tool")
    assert (model.calls, tools.executed) == (1, [])
    assert "rm" not in triage.outcome.detail and "run_shell" not in triage.outcome.detail


def test_model_error_escalates_with_the_type_only():
    def broken(i):
        raise RuntimeError("SECRET evidence text in an error message")

    triage, model, tools = run(broken)
    assert_escalated(triage, "model_error")
    assert triage.stop_reason == "error"
    assert "SECRET" not in json.dumps(triage.as_dict())


# --- what a run keeps ------------------------------------------------------------------------------


def test_triage_keeps_no_evidence_text_and_no_prompt():
    triage, _, _ = run([call("read_evidence", {"name": "disk"}), report(**good_report())])
    kept = json.dumps(triage.as_dict())
    assert "kubelet reports disk pressure" not in kept
    assert "SYSTEM-PROMPT-CANARY" not in kept


def test_every_reason_is_listed():
    assert set(limits.STOP_REASONS.values()) <= set(limits.REASONS)
    with pytest.raises(ValueError):
        limits.Guard(limits.Limits(), output.OUTPUT_TOOL).stop(None, "made_up")


def test_strands_limits_are_the_brief_values():
    assert limits.Limits().strands() == {"turns": 6, "total_tokens": 40_000, "structured_output_attempts": 2}
    assert (limits.Limits().tool_calls, limits.Limits().loop_repeat, limits.Limits().wall_clock_s) == (8, 3, 90.0)


# --- the output tool -------------------------------------------------------------------------------


def test_output_tool_matches_schema_2():
    """The model sees every rule of schema 2, and that every field is required: what the tool does not say,
    Nova Lite gets wrong, and that costs a turn or the answer."""
    from strands.tools.structured_output.structured_output_tool import StructuredOutputTool

    assert set(output.MODEL_FIELDS) == set(schema.FIELDS) - {"schema_version", "alert"}
    spec = StructuredOutputTool(output.report_triage).tool_spec
    assert spec["name"] == "report_triage"
    seen = spec["inputSchema"]["json"]
    assert seen["required"] == list(output.MODEL_FIELDS) == list(output.report_triage.model_fields)
    commit = seen["properties"].pop("revert_commit")
    text, null = commit.pop("oneOf")  # the one field written differently, for Strands
    assert null == {"type": "null"}
    assert {**commit, **text, "type": ["string", "null"]} == schema.PROPOSAL_SCHEMA["properties"]["revert_commit"]
    for name, field in seen["properties"].items():
        assert field == schema.PROPOSAL_SCHEMA["properties"][name]


def test_import_creates_no_client():
    """In a fresh interpreter: importing the core modules loads neither boto3, botocore nor Strands."""
    import subprocess
    import sys
    from pathlib import Path

    code = (
        "import sys, agent.core, agent.output, agent.limits, agent.model; "
        "print(sorted(m for m in ('boto3', 'botocore', 'strands') if m in sys.modules))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "[]"
