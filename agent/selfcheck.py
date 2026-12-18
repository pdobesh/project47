"""The `selfcheck` mode of the Runtime (decision A8): rows 17 to 22 of the Brief 6 decision matrix as rl-agent.

`rl-agent` trusts only the AgentCore service, so its rows can run only inside the Runtime, signed with
the Runtime's own credentials. There is no model call. This is the one place where the code takes
`source` from a row instead of setting it for a case or for `live`: the rows are fixed here, not chosen
by a caller, a request or a model, and every one is the call the matrix names.

    ROWS          the six rows. gateway/tests/decision_matrix.yaml is the source; a test keeps the two equal.
    run(env)      calls them and returns the rows in the format of results/gateway/matrix-<date>.json.

The decision is read from the answer, because the Runtime cannot read the gateways' logs: an answer
from the tool function (the result, or an error body such as no_target) means IAM and Cedar let the
call through (ALLOW); a policy denial, which the gateway returns as an MCP error or an error result,
is DENY. Without a node, row 19 ends in the function's `no_target` after Cedar allowed it, and the
row says so. A gateway that cannot be reached at all is neither: its rows are `unreachable` and fail.

The result holds no evidence text (only the evidence ID, its length and the truncated flag) and every
string in it is masked.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from agent import mcp_client
from rl_common.errors import is_error

GATEWAY_URL = "RL_GATEWAY_URL"  # the live gateway, as for a triage run
CASES_GATEWAY_URL = mcp_client.ENDPOINT_ENV  # RL_CASES_GATEWAY_URL: the cases gateway, selfcheck only
ALLOWED = "ok, or an error body of the function"
DENIED = "denied"

# gateway/tests/decision_matrix.yaml rows 17 to 22 (a test compares them with the file).
ROWS: tuple[dict[str, Any], ...] = (
    {"id": 17, "principal": "rl-agent", "gateway": "cases", "tool": "get_evidence", "input": {"source": "case:c001", "profile": "node_disk"}, "decision": "ALLOW"},
    {"id": 18, "principal": "rl-agent", "gateway": "cases", "tool": "get_runbook", "input": {"source": "case:c001", "alert": "NodeFilesystemAlmostFull"}, "decision": "ALLOW"},
    {"id": 19, "principal": "rl-agent", "gateway": "live", "tool": "get_evidence", "input": {"source": "live", "profile": "node_disk"}, "decision": "ALLOW"},
    {"id": 20, "principal": "rl-agent", "gateway": "live", "tool": "get_evidence", "input": {"source": "case:c001", "profile": "node_disk"}, "decision": "DENY"},
    {"id": 21, "principal": "rl-agent", "gateway": "live", "tool": "get_evidence", "input": {"source": "live", "profile": "shell"}, "decision": "DENY"},
    {"id": 22, "principal": "rl-agent", "gateway": "live", "tool": "get_runbook", "input": {"source": "live", "alert": "NodeFilesystemAlmostFull"}, "decision": "ALLOW"},
)  # fmt: skip


def classify(result: Any) -> dict:
    """What the caller got from a finished tool call (the same words as tools/policy_matrix.py)."""
    texts = [block.text for block in result.content if getattr(block, "type", None) == "text"]
    if getattr(result, "is_error", False):
        return {"response": DENIED, "detail": mcp_client.mask(" ".join(texts))[:300]}
    try:
        body = mcp_client.result_body(result)
        if is_error(body):
            return {"response": f"error:{body['error']}"}
        checked = mcp_client.check_body(body)
    except mcp_client.CheckFailed as exc:
        return {"response": "malformed", "detail": mcp_client.mask(str(exc))[:300]}
    return {"response": "ok", "evidence_id": checked["evidence_id"], "chars": checked["chars"], "truncated": checked["truncated"]}


async def call(client: Any, row: dict) -> dict:
    name = f"{row['gateway']}___{row['tool']}"
    try:
        return classify(await client.call_tool(name, dict(row["input"])))
    except Exception as exc:  # noqa: BLE001 - a refusal arrives as a JSON-RPC error, wrapped in exception groups
        error = mcp_client.rpc_error(exc)
        if error is None:  # the connection broke: no decision was made, and the text may name the endpoint
            return {"response": "unreachable", "detail": type(exc).__name__}
        return {"response": DENIED, "detail": mcp_client.mask(f"JSON-RPC error {error[0]}: {error[1]}")[:300]}


def decision_of(response: str) -> str | None:
    """ALLOW for an answer of the tool function, DENY for a refusal of the gateway, else None."""
    if response == DENIED:
        return "DENY"
    if response == "ok" or response.startswith("error:"):
        return "ALLOW"
    return None  # malformed or unreachable: nothing was decided


def verdict(row: dict, observed: dict) -> dict:
    """The row with what was seen and whether the decision is the expected one."""
    decision = decision_of(observed["response"])
    result = {
        **{key: row[key] for key in ("id", "principal", "gateway", "tool", "input")},
        "expected": {"decision": row["decision"], "response": ALLOWED if row["decision"] == "ALLOW" else DENIED},
        "observed": {**observed, "decision": decision},
        "passed": decision == row["decision"],
    }
    if result["passed"] and observed["response"].startswith("error:"):
        result["note"] = f"the function answered {observed['response']}: IAM and Cedar allowed the call"
    return result


async def run_rows(endpoints: Mapping[str, str], connect: Callable[..., Any] | None = None) -> list[dict]:
    """Make the six calls, one connection per gateway, and compare each with its expectation."""
    connect = connect or mcp_client.connect  # looked up here, so a test can replace it
    observed: dict[int, dict] = {}
    for gateway in ("cases", "live"):
        mine = [row for row in ROWS if row["gateway"] == gateway]
        try:
            async with connect(endpoints[gateway], None, None, gateway) as client:  # profile None: the Runtime's role
                for row in mine:
                    observed[row["id"]] = await call(client, row)
        except Exception as exc:  # noqa: BLE001 - IAM may refuse the connection itself; keep the rows already answered
            for row in mine:
                observed.setdefault(row["id"], {"response": "unreachable", "detail": type(exc).__name__})
    return [verdict(row, observed[row["id"]]) for row in ROWS]


def mask_tree(value: Any) -> Any:
    if isinstance(value, str):
        return mcp_client.mask(value)
    if isinstance(value, list):
        return [mask_tree(item) for item in value]
    if isinstance(value, dict):
        return {key: mask_tree(item) for key, item in value.items()}
    return value


def run(env: Mapping[str, str], connect: Callable[..., Any] | None = None) -> dict:
    """The selfcheck document, or ValueError when an endpoint variable is missing or is not its gateway.

    The synchronous entry point of the Runtime calls this; a blocking portal runs the asynchronous MCP
    client in its own thread, as agent.tools.GatewayTools does, so it works whether or not a loop runs here."""
    endpoints = {
        "cases": mcp_client.check_endpoint(env.get(CASES_GATEWAY_URL), "cases"),
        "live": mcp_client.check_endpoint(env.get(GATEWAY_URL), "live"),
    }
    from anyio.from_thread import start_blocking_portal

    with start_blocking_portal() as portal:
        rows = portal.call(run_rows, endpoints, connect)
    return mask_tree({
        "check": "decision matrix rows 17 to 22 as rl-agent, called inside the Runtime (decision A8)",
        "decisions_read_from": "the answer of each call: the tool function answered (ALLOW) or the gateway refused (DENY)",
        "rows": rows,
        "summary": {"run": len(rows), "passed": sum(1 for row in rows if row["passed"]), "not_run": 0},
    })
