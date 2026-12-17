"""The one grant that lets the apply role create a gateway's delivery source (Phase B5).

PutDeliverySource on a gateway is refused without bedrock-agentcore:AllowVendedLogDeliveryForResource on
that gateway (CloudTrail, 2026-12-17), although the AWS action reference lists it for memory and
payment-manager resources only. The IAM policy simulator shares that reference and answers
implicitDeny for a gateway, so tools/check_golden.py has no case for it; this test pins the statement
in the golden files instead. No AWS, no network."""

from __future__ import annotations

import json
from pathlib import Path

GOLDEN = Path(__file__).resolve().parents[2] / "bootstrap" / "tests" / "golden"
ACTION = "bedrock-agentcore:AllowVendedLogDeliveryForResource"
APPLY_ROLE = "rl-" + "apply"


def statements(role: str) -> list[dict]:
    document = json.loads((GOLDEN / f"{role}.json").read_text(encoding="utf-8"))
    return [s for policy in document["inline_policies"].values() for s in policy["Statement"]]


def actions(statement: dict) -> list[str]:
    # A statement with NotAction has no action list. Only a Deny may use it (the CI roles' denies);
    # an Allow with NotAction would grant everything else, so the test fails on it.
    if "NotAction" in statement:
        assert statement["Effect"] == "Deny", "an Allow statement uses NotAction"
        return []
    value = statement["Action"]
    return value if isinstance(value, list) else [value]


def test_the_apply_role_has_exactly_one_grant_on_the_lab_gateways_and_nothing_else_in_it():
    holders = [s for s in statements(APPLY_ROLE) if ACTION in actions(s)]
    assert len(holders) == 1
    (grant,) = holders
    assert grant["Effect"] == "Allow"
    assert actions(grant) == [ACTION], "the statement grants this one action and no other"
    assert grant["Resource"] == "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-*"
    assert "Condition" not in grant and "NotResource" not in grant


def test_no_other_role_holds_the_action_and_no_role_holds_an_agentcore_wildcard():
    for path in sorted(GOLDEN.glob("rl-*.json")):
        role = path.stem
        for statement in statements(role):
            if role != APPLY_ROLE:
                assert ACTION not in actions(statement), f"{role} must not hold {ACTION}"
            assert not any(a.endswith(":*") or a == "*" for a in actions(statement)), f"{role}: a wildcard action"
