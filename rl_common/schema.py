"""Proposal schema version 2 (decision S1, brief step 3), defined here once.

The agent checks the model's answer against it, the evaluation harness checks stored proposals with
it, and the migration from Brief 5 writes proposals that pass it. The model's tool spec is derived
from it in Phase A7. Checking needs `jsonschema`, which the tool functions never import (decision
T5), so it is imported inside validator() only.

Fields:
  schema_version  always 2.
  alert           the alert that started the triage. Null only in proposals migrated from Brief 5,
                  whose cases name no alert.
  root_cause      one of ROOT_CAUSES.
  confidence      0 to 1.
  evidence_ids    SHA-256 IDs of tool results (decision S2); at least one unless root_cause is none.
                  Whether a tool returned each ID in this run is checked by
                  rl_common.evidence.unknown_ids(), not by the schema.
  action_class    one of ACTION_CLASSES.
  runbook_step    one of RUNBOOK_STEPS, or null. Null unless action_class is runbook_step.
  revert_commit   a full commit SHA (40 lower-case hex digits), or null. Null unless action_class is
                  propose_pr.
  summary         at most 600 characters for the on-call engineer. No commands.

The two "null unless" rules only forbid a step or a commit on the wrong class: a runbook_step or
propose_pr answer may still leave them null, so a migrated Brief 5 proposal stays valid.
"""

from __future__ import annotations

from functools import lru_cache

SCHEMA_VERSION = 2
ROOT_CAUSES = ("disk_full_deleted_open", "oom_kill", "bad_release_config", "backup_stale", "none", "unknown")
ACTION_CLASSES = ("runbook_step", "propose_pr", "escalate", "no_action")
# The steps of the stand-in runbooks (decision X2): one per root cause whose action is runbook_step.
# Phase A4 writes those runbooks with exactly these names; real runbooks (Briefs 3-4) replace both.
RUNBOOK_STEPS = ("release_deleted_open_files", "rerun_backup_job")
SUMMARY_MAX_CHARS = 600
# "$" in Python's re (and so in jsonschema) also matches before a final line break, which would let
# "<id>\n" through. "(?!\n)$" ends a match at the end of the text in Python and in ECMA-262 alike.
ALERT_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}(?!\n)$"
EVIDENCE_ID_PATTERN = r"^[0-9a-f]{64}(?!\n)$"
COMMIT_PATTERN = r"^[0-9a-f]{40}(?!\n)$"

PROPOSAL_SCHEMA: dict = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "proposal",
    "description": "A triage proposal, schema version 2.",
    "type": "object",
    "properties": {
        "schema_version": {"const": SCHEMA_VERSION},
        "alert": {
            "type": ["string", "null"],
            "pattern": ALERT_PATTERN,
            "description": "The alert that started the triage.",
        },
        "root_cause": {
            "type": "string",
            "enum": list(ROOT_CAUSES),
            "description": "The single most likely root cause. none = nothing is wrong. "
            "unknown = the evidence does not support any listed cause.",
        },
        "confidence": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
            "description": "How sure you are, from 0 to 1.",
        },
        "evidence_ids": {
            "type": "array",
            "items": {"type": "string", "pattern": EVIDENCE_ID_PATTERN},
            "description": "The evidence_id of every tool result that supports the root cause. "
            "At least one unless root_cause is none.",
        },
        "action_class": {
            "type": "string",
            "enum": list(ACTION_CLASSES),
            "description": "The class of action to take. Name a class, not commands.",
        },
        "runbook_step": {
            "enum": [*RUNBOOK_STEPS, None],
            "description": "The runbook step to run. Null unless action_class is runbook_step.",
        },
        "revert_commit": {
            "type": ["string", "null"],
            "pattern": COMMIT_PATTERN,
            "description": "The full SHA of the commit to revert. Null unless action_class is propose_pr.",
        },
        "summary": {
            "type": "string",
            "maxLength": SUMMARY_MAX_CHARS,
            "description": "One or two sentences for the on-call engineer: what you found and what "
            "the action class means here. No commands.",
        },
    },
    "required": [
        "schema_version",
        "alert",
        "root_cause",
        "confidence",
        "evidence_ids",
        "action_class",
        "runbook_step",
        "revert_commit",
        "summary",
    ],
    "additionalProperties": False,
    "allOf": [
        {
            "if": {"properties": {"root_cause": {"not": {"const": "none"}}}},
            "then": {"properties": {"evidence_ids": {"minItems": 1}}},
        },
        {
            "if": {"properties": {"action_class": {"not": {"const": "runbook_step"}}}},
            "then": {"properties": {"runbook_step": {"const": None}}},
        },
        {
            "if": {"properties": {"action_class": {"not": {"const": "propose_pr"}}}},
            "then": {"properties": {"revert_commit": {"const": None}}},
        },
    ],
}
FIELDS = tuple(PROPOSAL_SCHEMA["required"])


@lru_cache(maxsize=1)
def validator():
    """A Draft 2020-12 validator for PROPOSAL_SCHEMA."""
    import jsonschema  # not at module level: see the module docstring

    return jsonschema.Draft202012Validator(PROPOSAL_SCHEMA)


def problems(proposal: object) -> list[str]:
    """Every schema problem of a proposal as "<path>: <message>", sorted. Empty means valid."""
    errors = validator().iter_errors(proposal)
    found = [("/".join(str(p) for p in e.absolute_path) or "(top)", e.message) for e in errors]
    return [f"{where}: {message}" for where, message in sorted(found)]


def is_valid(proposal: object) -> bool:
    return not problems(proposal)
