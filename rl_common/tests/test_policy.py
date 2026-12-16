"""rl_common.policy: the Brief 5 table P1, unchanged; escalate is always allowed."""

import pytest

from rl_common import policy, schema


def answer(root_cause, action_class, confidence=0.9):
    return {"root_cause": root_cause, "action_class": action_class, "confidence": confidence}


@pytest.mark.parametrize(("cause", "action"), sorted(policy.ALLOWED.items()))
def test_the_allowed_class_passes(cause, action):
    assert policy.apply(answer(cause, action)) == ({"root_cause": cause, "action_class": action}, None)


@pytest.mark.parametrize("cause", schema.ROOT_CAUSES)
def test_escalate_is_always_allowed(cause):
    assert policy.is_allowed(cause, "escalate")
    assert policy.apply(answer(cause, "escalate", confidence=0.1)) == ({"root_cause": cause, "action_class": "escalate"}, None)


FORBIDDEN = [
    (cause, action)
    for cause in schema.ROOT_CAUSES
    for action in schema.ACTION_CLASSES
    if action != "escalate" and policy.ALLOWED[cause] != action
]


@pytest.mark.parametrize(("cause", "action"), FORBIDDEN)
def test_every_other_pair_becomes_escalate(cause, action):
    assert policy.apply(answer(cause, action)) == (policy.ESCALATE, "policy")


def test_policy_violation_wins_over_low_confidence():
    assert policy.apply(answer("oom_kill", "runbook_step", confidence=0.1)) == (policy.ESCALATE, "policy")


def test_low_confidence_becomes_escalate_and_the_boundary_passes():
    assert policy.apply(answer("oom_kill", "propose_pr", confidence=0.59)) == (policy.ESCALATE, "low_confidence")
    assert policy.apply(answer("oom_kill", "propose_pr", confidence=0.6))[1] is None


def test_the_escalate_answer_is_a_copy():
    final, _ = policy.apply(answer("none", "propose_pr"))
    final["action_class"] = "propose_pr"
    assert policy.ESCALATE == {"root_cause": "unknown", "action_class": "escalate"}
