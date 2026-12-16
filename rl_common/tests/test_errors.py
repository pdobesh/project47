"""rl_common.errors: every expected failure is a two-key body, and only listed codes exist."""

import json

import pytest

from rl_common.errors import RETRYABLE, ToolError, error_body, is_error
from rl_common.evidence import prepare


@pytest.mark.parametrize("code", sorted(RETRYABLE))
def test_every_body_has_exactly_error_and_retryable(code):
    body = error_body(code)
    assert body == {"error": code, "retryable": RETRYABLE[code]}
    assert isinstance(body["retryable"], bool)
    assert json.loads(json.dumps(body)) == body
    assert is_error(body)


def test_codes_named_in_the_plan_exist_with_their_retry_flag():
    # Decisions S4, K1 and L1.
    assert {k: RETRYABLE[k] for k in ("bad_source", "bad_profile", "bad_pod", "not_found")} == dict.fromkeys(
        ("bad_source", "bad_profile", "bad_pod", "not_found"), False
    )
    assert RETRYABLE["timeout"] is True
    assert RETRYABLE["no_target"] is True
    assert RETRYABLE["agent disabled"] is False


def test_an_unlisted_code_is_a_bug():
    with pytest.raises(ValueError):
        error_body("AccessDenied")
    with pytest.raises(ValueError):
        ToolError("Traceback (most recent call last)")


def test_tool_error_carries_its_body():
    err = ToolError("bad_pod")
    assert err.code == "bad_pod"
    assert str(err) == "bad_pod"
    assert err.body() == {"error": "bad_pod", "retryable": False}


@pytest.mark.parametrize(
    "body",
    [
        prepare("evidence").result(),
        {"error": "bad_pod", "retryable": True},
        {"error": "bad_pod", "retryable": 0},
        {"error": "boom", "retryable": False},
        {"error": "bad_pod", "retryable": False, "detail": "stack trace"},
        {"error": "bad_pod"},
        "bad_pod",
        None,
    ],
)
def test_is_error_rejects_anything_else(body):
    assert not is_error(body)
