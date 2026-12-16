"""rl_common.schema: proposal schema 2 accepts a well-formed proposal and rejects each kind of fault."""

import json

import jsonschema
import pytest

from rl_common import policy, schema

ID_A = "a" * 64
ID_B = "0123456789abcdef" * 4
COMMIT = "4be1a07c9d2e8f1a3b5c7d9e0f2a4b6c8d0e1f3a"


def proposal(**changes) -> dict:
    base = {
        "schema_version": 2,
        "alert": "NodeDiskPressure",
        "root_cause": "disk_full_deleted_open",
        "confidence": 0.9,
        "evidence_ids": [ID_A, ID_B],
        "action_class": "runbook_step",
        "runbook_step": "release_deleted_open_files",
        "revert_commit": None,
        "summary": "A deleted log file is still held open and fills /var/lib.",
    }
    base.update(changes)
    return base


def test_schema_is_a_valid_draft_2020_12_schema():
    jsonschema.Draft202012Validator.check_schema(schema.PROPOSAL_SCHEMA)


def test_schema_is_plain_json():
    assert json.loads(json.dumps(schema.PROPOSAL_SCHEMA)) == schema.PROPOSAL_SCHEMA


def test_fields_are_exactly_the_nine_of_decision_s1():
    assert schema.FIELDS == (
        "schema_version",
        "alert",
        "root_cause",
        "confidence",
        "evidence_ids",
        "action_class",
        "runbook_step",
        "revert_commit",
        "summary",
    )
    assert set(schema.PROPOSAL_SCHEMA["properties"]) == set(schema.FIELDS)


VALID = [
    proposal(),
    proposal(alert=None),
    proposal(runbook_step=None),
    proposal(root_cause="oom_kill", action_class="propose_pr", runbook_step=None, revert_commit=COMMIT),
    proposal(root_cause="bad_release_config", action_class="propose_pr", runbook_step=None, revert_commit=None),
    proposal(root_cause="none", action_class="no_action", runbook_step=None, evidence_ids=[]),
    proposal(root_cause="unknown", action_class="escalate", runbook_step=None, confidence=0),
    proposal(confidence=1),
    proposal(evidence_ids=[ID_A, ID_A]),
    proposal(summary=""),
    proposal(summary="x" * 600),
]


@pytest.mark.parametrize("good", VALID)
def test_valid_proposals_pass(good):
    assert schema.problems(good) == []
    assert schema.is_valid(good)


def without(field: str) -> dict:
    p = proposal()
    del p[field]
    return p


INVALID = [
    # (proposal, a word the first problem must contain)
    (proposal(schema_version=1), "schema_version"),
    (proposal(schema_version="2"), "schema_version"),
    (proposal(extra="x"), "Additional properties"),
    (proposal(proposal="Brief 5 field name"), "Additional properties"),
    (proposal(evidence_refs=[{"tool": "node_disk", "lines": [1]}]), "Additional properties"),
    (proposal(alert=""), "alert"),
    (proposal(alert="Node Disk Pressure"), "alert"),
    (proposal(alert="x" * 129), "alert"),
    (proposal(alert="NodeDiskPressure\n"), "alert"),
    (proposal(root_cause="disk_full"), "root_cause"),
    (proposal(confidence=1.01), "confidence"),
    (proposal(confidence=-0.1), "confidence"),
    (proposal(confidence="0.9"), "confidence"),
    (proposal(confidence=True), "confidence"),
    (proposal(evidence_ids=[]), "evidence_ids"),
    (proposal(evidence_ids=ID_A), "evidence_ids"),
    (proposal(evidence_ids=["A" * 64]), "evidence_ids/0"),
    (proposal(evidence_ids=[ID_A[:63]]), "evidence_ids/0"),
    (proposal(evidence_ids=[ID_A + "\n"]), "evidence_ids/0"),
    (proposal(action_class="restart"), "action_class"),
    (proposal(runbook_step="delete_namespace"), "runbook_step"),
    (proposal(root_cause="unknown", action_class="escalate"), "runbook_step"),
    (proposal(revert_commit=COMMIT), "revert_commit"),
    (proposal(action_class="propose_pr", root_cause="oom_kill", runbook_step=None, revert_commit="4be1a07"), "revert_commit"),
    (proposal(action_class="propose_pr", root_cause="oom_kill", runbook_step=None, revert_commit=COMMIT.upper()), "revert_commit"),
    (proposal(action_class="propose_pr", root_cause="oom_kill", runbook_step=None, revert_commit=COMMIT + "\n"), "revert_commit"),
    (proposal(summary="x" * 601), "summary"),
    (proposal(summary=None), "summary"),
    ("not an object", "(top)"),
    ([], "(top)"),
]


@pytest.mark.parametrize(("bad", "word"), INVALID)
def test_each_fault_is_reported(bad, word):
    found = schema.problems(bad)
    assert found, "expected at least one problem"
    assert any(word in p for p in found), found
    assert not schema.is_valid(bad)


@pytest.mark.parametrize("field", schema.FIELDS)
def test_every_field_is_required(field):
    found = schema.problems(without(field))
    assert any(f"'{field}' is a required property" in p for p in found), found


def test_problems_are_sorted_and_name_the_path():
    found = schema.problems(proposal(confidence=2, summary="x" * 601))
    assert found == sorted(found)
    assert found[0].startswith("confidence: ")
    assert found[1].startswith("summary: ")


def test_enums_match_the_policy_table():
    assert set(schema.ROOT_CAUSES) == set(policy.ALLOWED)
    assert set(policy.ALLOWED.values()) <= set(schema.ACTION_CLASSES)
    assert set(policy.ESCALATE.values()) <= set(schema.ROOT_CAUSES) | set(schema.ACTION_CLASSES)


def test_one_runbook_step_per_cause_whose_action_is_a_runbook_step():
    runbook_causes = [cause for cause, action in policy.ALLOWED.items() if action == "runbook_step"]
    assert len(schema.RUNBOOK_STEPS) == len(runbook_causes) == len(set(schema.RUNBOOK_STEPS))
