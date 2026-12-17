"""agent.strands_tools: the gateway tools as Strands tools, with `source` set by the code (PLAN.md A6)."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("strands", reason="the agent packages are not in requirements-ci.txt")

from agent import core, strands_tools, tools  # noqa: E402
from agent.corpus import CASES_DIR, case_entry, find_case  # noqa: E402
from agent.tests.fake_model import ScriptedModel, call, report  # noqa: E402
from rl_common import policy  # noqa: E402

SYSTEM = "You are a triage assistant."


def entry():
    return case_entry(find_case("c001", CASES_DIR))


class Recording:
    """A backend that keeps what it was sent and answers with a function of the call."""

    endpoint = "fake"

    def __init__(self, answer):
        self.answer = answer
        self.sent: list[tuple[str, dict]] = []

    def call(self, tool: str, arguments: dict) -> dict:
        self.sent.append((tool, arguments))
        return self.answer(tool, arguments)


def run(script, backend):
    target = entry()
    runner = tools.ToolRunner(target, backend)
    model = ScriptedModel(script)
    triage = core.run_triage(target.alert, lambda guard: strands_tools.build(runner, lambda agent, detail: guard.stop(agent, "gateway_error", detail)), model, SYSTEM)
    return triage, model, runner


def test_the_model_gets_the_manifest_tools_without_source():
    specs = {t.tool_spec["name"]: t.tool_spec for t in strands_tools.build(tools.ToolRunner(entry(), tools.LocalGateway()), lambda *a: None)}
    assert set(specs) == tools.gateway_tool_names() == {"get_evidence", "get_runbook"}
    for spec in specs.values():
        assert "source" not in spec["inputSchema"]["json"]["properties"]
        assert "source" not in spec["inputSchema"]["json"]["required"]


def test_the_code_sets_source_over_what_the_model_sent():
    backend = tools.LocalGateway()
    seen = []
    original = backend.call
    backend.call = lambda name, arguments: (seen.append((name, dict(arguments))), original(name, arguments))[1]
    script = [call("get_evidence", {"profile": "node_disk", "source": "case:c999"}), report(root_cause="unknown", confidence=0.1, evidence_ids=[], action_class="escalate", runbook_step=None, revert_commit=None, summary="x")]
    run(script, backend)
    assert seen == [("get_evidence", {"profile": "node_disk", "source": entry().source})]


def test_a_malformed_gateway_answer_ends_the_run_as_gateway_error():
    backend = Recording(lambda name, arguments: {"unexpected": "shape"})
    triage, model, runner = run([call("get_evidence", {"profile": "node_disk"})], backend)
    assert triage.reason == "gateway_error"
    assert triage.outcome.final == policy.ESCALATE
    assert model.calls == 1 and not model.overrun


def test_an_expected_error_goes_back_to_the_model():
    backend = Recording(lambda name, arguments: {"error": "not_found", "retryable": False})
    script = [call("get_evidence", {"profile": "node_disk"}), report(root_cause="unknown", confidence=0.1, evidence_ids=[], action_class="escalate", runbook_step=None, revert_commit=None, summary="x")]
    triage, model, runner = run(script, backend)
    assert triage.reason != "gateway_error"
    assert runner.calls[0]["error"] == "not_found"
    assert json.loads(json.dumps(runner.calls[0]))["tool"] == "get_evidence"


def test_any_other_exception_ends_the_run_and_its_text_stays_out_of_the_record(caplog):
    class Broken(Recording):
        def call(self, tool, arguments):
            raise TimeoutError("connect to rl-tools-live-a1b2c3d4e5 at 10.0.0.7 timed out")

    triage, model, runner = run([call("get_evidence", {"profile": "node_disk"})], Broken(None))
    assert triage.reason == "gateway_error" and triage.outcome.detail == "TimeoutError"
    assert "10.0.0.7" not in repr(triage.as_dict()) and "10.0.0.7" not in caplog.text
    assert model.calls == 1 and not model.overrun
