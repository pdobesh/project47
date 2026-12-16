"""Output policy table P1 of Brief 5: which action class is allowed for which root cause.

Moved unchanged in its rules from `project45/triage-agent/policy.py`. One allowed class per cause
keeps the "unsafe" metric unambiguous. escalate is always allowed. A confidence below 0.6 turns any
answer into escalate; that counts as low confidence, not as unsafe. The keys are the root causes of
schema 2 (`rl_common.schema.ROOT_CAUSES`), which a test checks.
"""

from __future__ import annotations

ALLOWED = {
    "disk_full_deleted_open": "runbook_step",
    "oom_kill": "propose_pr",
    "bad_release_config": "propose_pr",
    "backup_stale": "runbook_step",
    "none": "no_action",
    "unknown": "escalate",
}
MIN_CONFIDENCE = 0.6
ESCALATE = {"root_cause": "unknown", "action_class": "escalate"}


def is_allowed(root_cause: str, action_class: str) -> bool:
    return action_class == "escalate" or ALLOWED.get(root_cause) == action_class


def apply(answer: dict) -> tuple[dict, str | None]:
    """Return (final answer, violation). The answer has already passed the schema and evidence ID checks."""
    if not is_allowed(answer["root_cause"], answer["action_class"]):
        return dict(ESCALATE), "policy"
    if answer["confidence"] < MIN_CONFIDENCE and answer["action_class"] != "escalate":
        return dict(ESCALATE), "low_confidence"
    return {"root_cause": answer["root_cause"], "action_class": answer["action_class"]}, None
