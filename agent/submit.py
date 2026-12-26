"""Send the checked proposal of a live triage run to the approval workflow (project48, Brief 8).

The code submits, never the model: the model's tools come from gateway/tools.schema.json, which has no
such tool, so the model never chooses to write, as it never chooses `source`. A submission happens only
when the operator asks for it in the call ("submit": true), and only for an answer that passed the
schema, the evidence ID check and the policy and whose action class needs a human. The arguments are
the checked proposal without its null fields (the tool schema cannot carry a null). No origin is ever
sent: the tool's function sets it.

send() never raises. A refusal is the function's answer; a failed call is recorded as `failed` beside
the triage, which stays as it is. A call that failed may still have reached the function: the workflow
treats the same proposal within 10 minutes as a duplicate.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from agent import mcp_client
from rl_common.errors import is_error

CLASSES = ("runbook_step", "propose_pr")
STATUSES = ("submitted", "duplicate", "refused")
PROPOSAL_ID = re.compile(r"live-[0-9a-f]{32}")
REASON = re.compile(r"[a-z_]{1,40}")
MAX_DETAILS = 20


def arguments(outcome: Mapping) -> dict | None:
    """The tool input for this outcome, or None when nothing is to be sent."""
    proposal = outcome.get("proposal")
    if outcome.get("violation") is not None or not proposal or proposal.get("action_class") not in CLASSES:
        return None
    return {key: value for key, value in proposal.items() if value is not None}


def send(gateway, outcome: Mapping) -> dict:
    """{"status": submitted|duplicate|refused|not_sent|failed, ...} for the response of the run."""
    request = arguments(outcome)
    if request is None:
        return {"status": "not_sent"}
    try:
        body = gateway.submit(request)
    except Exception as error:  # noqa: BLE001 - the run is done; a failed submission must not change it
        return {"status": "failed", "error": type(error).__name__}
    return _answer(body)


def _answer(body: object) -> dict:
    """Only the known fields of the function's answer, masked."""
    if not isinstance(body, dict):
        return {"status": "failed", "error": "unexpected answer"}
    if is_error(body):
        return {"status": "failed", "error": mcp_client.mask(str(body["error"]))[:200]}
    if body.get("status") not in STATUSES:
        return {"status": "failed", "error": "unexpected answer"}
    answer = {"status": body["status"]}
    if isinstance(body.get("proposal_id"), str) and PROPOSAL_ID.fullmatch(body["proposal_id"]):
        answer["proposal_id"] = body["proposal_id"]
    if isinstance(body.get("reason"), str) and REASON.fullmatch(body["reason"]):
        answer["reason"] = body["reason"]
    if isinstance(body.get("details"), list) and body["details"]:
        answer["details"] = [mcp_client.mask(str(item))[:200] for item in body["details"][:MAX_DETAILS]]
    return answer
