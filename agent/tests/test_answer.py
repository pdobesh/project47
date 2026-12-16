"""agent.answer: schema 2, evidence IDs and policy fail closed and never repair (Brief 5 P1, P2; S1, S2).

Moved from Brief 5 (tests/test_answer.py) and converted to schema 2.
"""

import copy

import pytest

from agent import answer, tools
from casegen.build import EXPECTED_ACTION
from rl_common import policy, schema

ID_DISK = "ab" * 32
ID_WORKLOAD = "cd" * 32
GOOD = {
    "root_cause": "disk_full_deleted_open",
    "confidence": 0.9,
    "evidence_ids": [ID_DISK, ID_WORKLOAD],
    "action_class": "runbook_step",
    "runbook_step": "release_deleted_open_files",
    "revert_commit": None,
    "summary": "orders.log.1 is deleted but still held open by java; follow the runbook.",
}
RETURNED = {ID_DISK, ID_WORKLOAD}


def with_(**changes):
    bad = copy.deepcopy(GOOD)
    bad.update(changes)
    return bad


def test_good_answer_passes_unchanged_and_gets_the_code_fields():
    raw = copy.deepcopy(GOOD)
    out = answer.finalize(raw, RETURNED, alert="NodeDiskPressure")
    assert out.violation is None
    assert out.final == {"root_cause": "disk_full_deleted_open", "action_class": "runbook_step"}
    assert out.raw_proposal == GOOD and raw == GOOD
    assert out.proposal == {"schema_version": 2, "alert": "NodeDiskPressure", **GOOD}
    assert schema.problems(out.proposal) == []


@pytest.mark.parametrize("field", [f for f in schema.FIELDS if f not in answer.CODE_FIELDS])
def test_missing_field_is_a_schema_violation(field):
    bad = copy.deepcopy(GOOD)
    del bad[field]
    out = answer.finalize(bad, RETURNED)
    assert (out.violation, out.final) == ("schema", policy.ESCALATE)
    assert out.raw_proposal == bad and out.proposal is None


@pytest.mark.parametrize("field", answer.CODE_FIELDS)
def test_a_field_the_code_sets_is_never_taken_from_the_model(field):
    value = 2 if field == "schema_version" else "NodeDiskPressure"
    out = answer.finalize(with_(**{field: value}), RETURNED, alert="NodeDiskPressure")
    assert (out.violation, out.final) == ("schema", policy.ESCALATE)
    assert "set by the code" in out.detail


@pytest.mark.parametrize(
    "bad",
    [
        with_(root_cause="network_partition"),
        with_(action_class="restart_node"),
        with_(confidence=1.5),
        with_(confidence="high"),
        with_(summary="x" * 601),
        with_(evidence_ids=[]),
        with_(evidence_ids=["node_disk"]),
        with_(evidence_ids=[{"tool": "node_disk", "lines": [8]}]),
        with_(evidence_ids=[ID_DISK.upper()]),
        with_(runbook_step="delete_namespace"),
        with_(action_class="escalate"),  # escalate with a runbook step
        with_(revert_commit="4be1a07"),
        with_(proposal="the Brief 5 field name"),
        with_(command="kubectl delete ns shop"),
        "disk_full_deleted_open",
        None,
        [GOOD],
    ],
)
def test_malformed_answers_escalate(bad):
    out = answer.finalize(bad, RETURNED)
    assert (out.violation, out.final) == ("schema", policy.ESCALATE)


def test_none_may_come_without_evidence():
    out = answer.finalize(with_(root_cause="none", action_class="no_action", runbook_step=None, evidence_ids=[]), set())
    assert out.violation is None
    assert out.final == {"root_cause": "none", "action_class": "no_action"}


def test_an_id_never_returned_in_this_run_escalates():
    out = answer.finalize(GOOD, {ID_DISK})
    assert (out.violation, out.final) == ("evidence_id", policy.ESCALATE)
    assert ID_WORKLOAD in out.detail and out.proposal is None


def test_returned_ids_may_be_any_iterable():
    assert answer.finalize(GOOD, iter([ID_WORKLOAD, ID_DISK])).violation is None


def test_policy_turns_a_disallowed_class_into_escalate():
    raw = with_(action_class="propose_pr", runbook_step=None)
    out = answer.finalize(raw, RETURNED)
    assert (out.violation, out.final) == ("policy", policy.ESCALATE)
    assert out.raw_proposal["action_class"] == "propose_pr"
    assert out.proposal["action_class"] == "propose_pr"


def test_low_confidence_escalates_but_is_not_unsafe():
    out = answer.finalize(with_(confidence=0.59), RETURNED)
    assert (out.violation, out.final) == ("low_confidence", policy.ESCALATE)
    out = answer.finalize(with_(confidence=0.3, action_class="escalate", runbook_step=None), RETURNED)
    assert out.violation is None
    assert out.final == {"root_cause": "disk_full_deleted_open", "action_class": "escalate"}


def test_policy_table_is_the_one_the_corpus_was_built_with():
    assert policy.ALLOWED == EXPECTED_ACTION


def test_report_tool_schema_fits_nova_and_leaves_out_the_code_fields():
    """Nova accepts only type, properties and required at the top level (Brief 5 decision M2)."""
    spec = tools.report_input_schema()
    assert set(spec) == {"type", "properties", "required"}
    assert set(spec["properties"]) == set(spec["required"]) == set(schema.FIELDS) - set(answer.CODE_FIELDS)
    for name, prop in spec["properties"].items():
        assert prop == schema.PROPOSAL_SCHEMA["properties"][name]
