"""Expected tool errors (decision S4).

A tool function answers an expected failure with a JSON body {"error": <code>, "retryable": <bool>}
and never raises for it. It raises only on a bug. The codes are a closed set: a code that is not
listed here is itself a bug, and error_body() raises for it. No body carries an exception text,
because the gateway log stores every response body.

Inner helpers may raise ToolError; the tool function's entry point catches it and returns body().
"""

from __future__ import annotations

RETRYABLE = {
    "bad_input": False,  # an argument is missing, has the wrong type, or is not one of the tool's
    "bad_source": False,  # source does not match the gateway (decision S5)
    "bad_profile": False,  # profile is not one of the rl-evidence profiles
    "bad_pod": False,  # pod does not match ^[a-z0-9-]{1,63}$
    "bad_alert": False,  # the alert name does not match the alert pattern of schema 2
    "unknown_tool": False,  # the gateway asked for a tool this function does not serve
    "not_found": False,  # no evidence or runbook for a well-formed input
    "no_target": True,  # no instance carries the lab tag (decision L1)
    "timeout": True,  # the SSM command did not finish within the poll limit
    "unavailable": True,  # a dependency such as S3 or SSM failed for a reason that may pass
    "agent disabled": False,  # the kill switch /rl/agent/enabled is off or unreadable (decision K1)
}


class ToolError(Exception):
    """An expected failure, raised inside a tool function and turned into a body at its entry point."""

    def __init__(self, code: str):
        if code not in RETRYABLE:
            raise ValueError(f"unknown tool error code: {code!r}")
        super().__init__(code)
        self.code = code

    def body(self) -> dict:
        return error_body(self.code)


def error_body(code: str) -> dict:
    """The body for an expected failure."""
    if code not in RETRYABLE:
        raise ValueError(f"unknown tool error code: {code!r}")
    return {"error": code, "retryable": RETRYABLE[code]}


def is_error(body: object) -> bool:
    """True for an error body as error_body() builds it."""
    return (
        isinstance(body, dict)
        and set(body) == {"error", "retryable"}
        and body["error"] in RETRYABLE
        and body["retryable"] is RETRYABLE[body["error"]]
    )
