"""The offline decision matrix: the layers a call passes, in the order the gateway applies them (Phase B4).

    IAM       does the caller's role hold bedrock-agentcore:InvokeGateway on this gateway? Read from the
              golden role policies in bootstrap/tests/golden/. A caller with no golden file (claude-ro, an
              IAM user that holds AWS's ReadOnlyAccess) has no grant: that policy has no InvokeGateway,
              which tools/check_golden.py proves against the IAM policy simulator.
    Cedar     the four rendered policies in cedarpy, asked with the request the gateway builds: principal
              AgentCore::IamEntity whose id is the assumed-role ARN, action "<target>___<tool>", the gateway
              as resource, and the tool arguments as context.input (PLAN.md, section 3, decision C4).
    function  the tool function's own input check (gateway/functions/tool_input.py).

decide() returns the layer that decided and the outcome: "allow" (all three let the call through),
"deny" (IAM or Cedar) or "error:<code>" (the function). A row says which layer it expects to decide;
the test compares it, so a row cannot name Cedar for a call that IAM already stops.

Not covered here, by design: the Cedar release inside AgentCore can differ from cedarpy's, and the
principal id the gateway really passes is read from a span in Phase B5. Both forms of the id, with and
without the session name, are asked, and a row has to give the same answer for both.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import cedarpy
import yaml

from gateway.functions import tool_input
from gateway.functions.cases import handler as cases_handler
from gateway.policies import render

ROOT = Path(__file__).resolve().parents[2]
MATRIX = Path(__file__).with_name("decision_matrix.yaml")
GOLDEN_ROLES = ROOT / "bootstrap" / "tests" / "golden"
SCHEMAS = tool_input.load_tools()

ACCOUNT = render.TEST_ACCOUNT
INVOKE = "bedrock-agentcore:InvokeGateway"
SESSION = "matrix-session"
# The function's source rule per target: cases is the handler's own pattern; live is the literal "live"
# written in gateway/functions/live/handler.py (a test pins it there).
SOURCE_OK = {"cases": lambda value: cases_handler.SOURCE.fullmatch(value) is not None, "live": lambda value: value == "live"}


def load_rows() -> list[dict]:
    return yaml.safe_load(MATRIX.read_text(encoding="utf-8"))["rows"]


# --- IAM ----------------------------------------------------------------------------------------


def _list(value: object) -> list:
    return value if isinstance(value, list) else [value]


def _matches(pattern: str, text: str) -> bool:
    """IAM's * (any run of characters); every other character is literal."""
    return re.fullmatch(".*".join(re.escape(part) for part in pattern.split("*")), text) is not None


def iam_allows(role: str, gateway_arn: str) -> bool:
    """InvokeGateway on this gateway, from the role's golden inline policies; no golden file means no grant."""
    path = GOLDEN_ROLES / f"{role}.json"
    if not path.is_file():
        return False
    allowed = False
    for policy in json.loads(path.read_text(encoding="utf-8"))["inline_policies"].values():
        for statement in policy["Statement"]:
            if "NotAction" in statement or "NotResource" in statement or "Condition" in statement:
                if INVOKE in json.dumps(statement) or "bedrock-agentcore:*" in json.dumps(statement):
                    raise ValueError(f"{role}: the matrix evaluator does not read {sorted(statement)} on InvokeGateway")
                continue
            if INVOKE not in _list(statement["Action"]):
                continue
            hit = any(_matches(resource, gateway_arn) for resource in _list(statement["Resource"]))
            if hit and statement["Effect"] == "Deny":
                return False
            allowed = allowed or (hit and statement["Effect"] == "Allow")
    return allowed


# --- Cedar --------------------------------------------------------------------------------------


def policies() -> str:
    """All four rendered policies as one set, the way the one engine holds them."""
    return "\n".join(render.render_for_tests(name) for name in render.policy_names())


def principal_id(role: str, with_session: bool) -> str:
    kind = "user" if role == "claude-ro" else "assumed-role"
    return f"arn:aws:sts::{ACCOUNT}:{kind}/{role}" + (f"/{SESSION}" if with_session else "")


def cedar_allows(role: str, with_session: bool, gateway: str, tool: str, arguments: dict) -> bool:
    uid = principal_id(role, with_session)
    request = {
        "principal": f'AgentCore::IamEntity::"{uid}"',
        "action": f'AgentCore::Action::"{gateway}___{tool}"',
        "resource": f'AgentCore::Gateway::"{render.TEST_GATEWAY_ARNS[gateway]}"',
        "context": {"input": arguments},
    }
    entities = [{"uid": {"type": "AgentCore::IamEntity", "id": uid}, "attrs": {"id": uid}, "parents": []}]
    result = cedarpy.is_authorized(request, policies(), entities)
    if result.diagnostics.errors:
        raise ValueError(f"Cedar reported errors: {result.diagnostics.errors}")
    return result.allowed


# --- all three ----------------------------------------------------------------------------------


def function_error(row: dict) -> str | None:
    """The error code the tool function gives this input, or None when its input check passes."""
    try:
        tool_input.check_arguments(row["input"], SCHEMAS[row["tool"]], SOURCE_OK[row["gateway"]])
    except tool_input.ToolError as err:
        return err.code
    return None


def decide(row: dict, *, with_session: bool = False) -> tuple[str, str]:
    """(layer, outcome) for one row."""
    if not iam_allows(row["principal"], render.TEST_GATEWAY_ARNS[row["gateway"]]):
        return "iam", "deny"
    if not cedar_allows(row["principal"], with_session, row["gateway"], row["tool"], row["input"]):
        return "cedar", "deny"
    code = function_error(row)
    return ("function", f"error:{code}") if code else ("cedar", "allow")
