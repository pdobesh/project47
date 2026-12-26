"""The submission of a checked proposal (agent/submit.py): what is sent, when, and what is kept."""

from __future__ import annotations

import pytest

import contextlib
from types import SimpleNamespace

from agent import mcp_client, submit, tools

PROPOSAL = {"action_class": "runbook_step", "ssm_step": "restart-backup-timer", "patch": None, "cause": "backup_stale"}
PID = "live-" + "a" * 32


class Gateway:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.sent = answer, error, []

    def submit(self, proposal):
        self.sent.append(proposal)
        if self.error:
            raise self.error
        return self.answer


def outcome(proposal=PROPOSAL, violation=None):
    return {"proposal": proposal, "violation": violation}


def test_the_checked_proposal_is_sent_without_its_null_fields():
    gateway = Gateway({"status": "submitted", "proposal_id": PID, "reason": None, "details": []})
    assert submit.send(gateway, outcome()) == {"status": "submitted", "proposal_id": PID}
    assert gateway.sent == [{k: v for k, v in PROPOSAL.items() if v is not None}]


@pytest.mark.parametrize("value", [
    outcome(violation="evidence_id"),
    outcome(proposal=None),
    outcome(proposal={**PROPOSAL, "action_class": "escalate"}),
])
def test_nothing_is_sent_for_an_answer_that_needs_no_human(value):
    gateway = Gateway()
    assert submit.send(gateway, value) == {"status": "not_sent"}
    assert gateway.sent == []


def test_a_refusal_keeps_its_reason_and_masked_details():
    gateway = Gateway({"status": "refused", "reason": "too_many_open", "details": ["node 10.0.1.23"]})
    assert submit.send(gateway, outcome()) == {"status": "refused", "reason": "too_many_open", "details": ["node <ip>"]}


@pytest.mark.parametrize("gateway", [
    Gateway(error=RuntimeError("boom")),
    Gateway({"status": "approved"}),
    Gateway({"error": "bad_input", "retryable": False}),
    Gateway(["x"]),
])
def test_a_failed_call_is_recorded_and_never_raised(gateway):
    assert submit.send(gateway, outcome())["status"] == "failed"


def test_the_model_is_never_offered_the_submission():
    name = mcp_client.OPTIONAL_TOOLS[0].split("___")[1]
    assert name not in tools.gateway_tool_names()


@pytest.mark.parametrize("flag", [False, True])
def test_a_run_submits_only_when_asked(monkeypatch, flag):
    pytest.importorskip("strands", reason="the agent packages are not in requirements-ci.txt")
    from agent import core

    gateway = Gateway({"status": "submitted", "proposal_id": PID})
    result = SimpleNamespace(as_dict=lambda: {"outcome": outcome()})
    monkeypatch.setattr(core, "run_triage", lambda *args, **kwargs: result)
    target = SimpleNamespace(alert="NodeDiskFull", source="live")
    run = core.run_through(contextlib.nullcontext(gateway), target, None, "", submit=flag)
    assert len(gateway.sent) == (1 if flag else 0)
    assert ("submission" in run) is flag


@pytest.mark.parametrize("flag, expected",[(True, True), ("true", False), (1, False), (None, False)])
def test_only_the_json_value_true_asks_for_a_submission(monkeypatch, flag, expected):
    pytest.importorskip("bedrock_agentcore", reason="the agent packages are not in requirements-ci.txt")
    from agent import runtime_app

    seen = []
    monkeypatch.setattr(runtime_app, "triage", lambda alert, env, submit=False: seen.append(submit) or {})
    runtime_app.invoke({"mode": "triage", "alert": "NodeDiskFull", "submit": flag})
    assert seen == [expected]
