"""The decision matrix against the live gateways (Phase B6, brief step 14).

    python tools/policy_matrix.py --dry-run                     # the rows and what each should give, no AWS
    python tools/policy_matrix.py --profile rl-triage [--save]  # run the rows of the principal this profile signs as

The rows are gateway/tests/decision_matrix.yaml, the same rows the offline matrix runs. A profile runs
the rows whose principal is the identity it signs as (rl-triage runs rows 1 to 14 and 23; the profile
default, claude-ro, runs row 15); the other rows are listed as not run. Nothing is created or changed.

What each row should give is worked out offline from the golden role policies, the rendered Cedar
policies and the tool function's input check (gateway/tests/matrix.py), for the mode the gateway is in:
  decision  ALLOW or DENY of the policy engine, or none when IAM refuses the connection first
  response  ok | error:<code> (the function) | denied (the gateway) | iam_denied (HTTP 401 or 403)
In LOG_ONLY a DENY changes nothing: the call still reaches the function. In ENFORCE it stops at the
gateway.

Observed: the response is what the caller got. The decision is read from the application log of the
gateway ("Policy evaluation completed", "Policy evaluation denied request"), not from a span (B5:
in LOG_ONLY the span holds LOG_ONLY_ASYNC). The calls run one after another and the log events are
matched to them in time order; a different number of events fails the run. Each event also names the
caller (principal.entityId), which is checked against the row's principal.

The report is masked (agent.mcp_client.mask) and holds no evidence text, only the evidence ID. The calls
are made as the profile; the gateways and the log are read as the profile `default` (claude-ro).
boto3 and the MCP packages are imported where they are used: CI has none of them.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))  # run as a script: python tools/policy_matrix.py

from agent import mcp_client  # noqa: E402
from gateway.policies import render  # noqa: E402
from gateway.tests import matrix  # noqa: E402
from rl_common.errors import is_error  # noqa: E402

REGION = "eu-north-1"
READ_PROFILE = "default"  # claude-ro: reads the gateways and their logs
LOG_GROUP = "/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/rl-tools-{gateway}"
DECISION_LOGS = {"Policy evaluation completed": "ALLOW", "Policy evaluation denied request": "DENY"}
LOG_WAIT_SECONDS = 150
IAM_REFUSED = (401, 403)


class MatrixFailed(Exception):
    """The run could not be completed or compared (not a row that differs: that is a report)."""


# --- who signs ----------------------------------------------------------------------------------


def principal_of(arn: str) -> str:
    """The row principal an identity ARN stands for: the role of an assumed role, or the user name."""
    role = re.fullmatch(r"arn:aws:sts::\d{12}:assumed-role/([A-Za-z0-9+=,.@_-]+)/.+", arn)
    if role:
        return role.group(1)
    user = re.fullmatch(r"arn:aws:iam::\d{12}:user/(?:.+/)?([A-Za-z0-9+=,.@_-]+)", arn)
    if user:
        return user.group(1)
    raise MatrixFailed(f"cannot tell the principal from {mcp_client.mask(arn)}")


# --- what each row should give -------------------------------------------------------------------


def missing_required(row: dict) -> bool:
    """True when the call leaves out a field the tool's input schema requires (the gateway refuses it)."""
    required = matrix.SCHEMAS[row["tool"]].get("required", [])
    return any(name not in row["input"] for name in required)


def expectation(row: dict, mode: str) -> dict:
    """{"decision", "response"} the row should give with the gateway in this mode (LOG_ONLY or ENFORCE)."""
    gateway_arn = render.TEST_GATEWAY_ARNS[row["gateway"]]
    if not matrix.iam_allows(row["principal"], gateway_arn):
        return {"decision": None, "response": "iam_denied"}
    allowed = matrix.cedar_allows(row["principal"], False, row["gateway"], row["tool"], row["input"])
    if missing_required(row):
        # Seen in B6 (row 8): the gateway checks the tool's input schema before the function, in either
        # mode, and answers a ValidationException; the policy engine logs a DENY (evaluation error).
        return {"decision": "DENY", "response": "denied"}
    code = matrix.function_error(row)
    if not allowed and mode == "ENFORCE":
        response = "denied"
    else:
        response = f"error:{code}" if code else "ok"
    return {"decision": "ALLOW" if allowed else "DENY", "response": response}


def plan_rows(rows: list[dict], principal: str | None, modes: dict[str, str]) -> list[dict]:
    """Every row with its expectation, or the reason it is not run, in the order of the file."""
    planned = []
    for row in rows:
        item = {"id": row["id"], "principal": row["principal"], "gateway": row["gateway"], "tool": row["tool"], "input": row["input"]}
        if principal is None or row["principal"] == principal:
            item["expected"] = expectation(row, modes[row["gateway"]])
        else:
            item["not_run"] = f"the row is for {row['principal']}"
        planned.append(item)
    return planned


# --- one call -----------------------------------------------------------------------------------


def classify(result: Any) -> dict:
    """What the caller got from a finished tool call."""
    texts = [block.text for block in result.content if getattr(block, "type", None) == "text"]
    if getattr(result, "is_error", False):
        return {"response": "denied", "detail": mcp_client.mask(" ".join(texts))[:300]}
    try:
        body = mcp_client.result_body(result)
        if is_error(body):
            return {"response": f"error:{body['error']}"}
        checked = mcp_client.check_body(body)
    except mcp_client.CheckFailed as exc:
        return {"response": "malformed", "detail": mcp_client.mask(str(exc))[:300]}
    return {"response": "ok", "evidence_id": checked["evidence_id"], "chars": checked["chars"], "truncated": checked["truncated"]}


def classify_exception(exc: BaseException) -> dict:
    """A call the gateway refused with a JSON-RPC error."""
    error = mcp_client.rpc_error(exc)
    if error is None:
        raise exc
    return {"response": "denied", "detail": mcp_client.mask(f"JSON-RPC error {error[0]}: {error[1]}")[:300]}


async def call(client: Any, item: dict) -> dict:
    name = f"{item['gateway']}___{item['tool']}"
    try:
        return classify(await client.call_tool(name, dict(item["input"])))
    except Exception as exc:  # noqa: BLE001 - a refusal arrives wrapped in exception groups
        return classify_exception(exc)


async def refused_connection(connect: Callable[..., Any], endpoint: str, profile: str, kind: str) -> dict:
    """The row of a caller IAM keeps out: the connection itself must be refused with 401 or 403."""
    refused: list[int] = []
    try:
        async with connect(endpoint, profile, refused, kind) as client:
            await client.list_tools()
    except Exception as exc:  # noqa: BLE001
        if refused and refused[0] in IAM_REFUSED:
            error = mcp_client.rpc_error(exc)
            return {"response": "iam_denied", "http_status": refused[0], "detail": mcp_client.mask(f"{error[0]}: {error[1]}")[:300] if error else None}
        raise
    return {"response": "ok", "detail": "the connection was not refused"}


# --- the decisions in the application log ---------------------------------------------------------


def parse_events(messages: list[str]) -> list[dict]:
    """The policy decisions in time-ordered log messages: decision, reason, determining policies, principal."""
    events = []
    for message in messages:
        try:
            body = json.loads(message)["body"]
        except (ValueError, KeyError, TypeError):
            continue
        decision = DECISION_LOGS.get(body.get("log")) if isinstance(body, dict) else None
        policy = body.get("policy") if decision else None
        if not isinstance(policy, dict) or policy.get("decision") != decision:
            continue
        principal = policy.get("principal") or {}
        events.append({
            "decision": decision,
            "reason": policy.get("reason"),
            "determining_policies": [re.sub(r"-[a-z0-9]{10}$", "-<suffix>", p) for p in policy.get("determiningPolicies", [])],
            "principal": principal.get("entityId"),
        })
    return events


def read_events(logs: Any, gateway: str, since: float, wanted: int, wait: float = LOG_WAIT_SECONDS) -> list[dict]:
    """The policy events of the gateway's log since the time, waiting until there are as many as calls."""
    group = LOG_GROUP.format(gateway=gateway)
    deadline = time.monotonic() + wait
    while True:
        query = logs.start_query(
            logGroupName=group, startTime=int(since) - 5, endTime=int(time.time()) + 5,
            queryString="fields @timestamp, @message | filter @message like /Policy evaluation/ | sort @timestamp asc | limit 200",
        )
        while True:
            result = logs.get_query_results(queryId=query["queryId"])
            if result["status"] in ("Complete", "Failed", "Cancelled"):
                break
            time.sleep(2)
        if result["status"] != "Complete":
            raise MatrixFailed(f"the log query ended as {result['status']}")
        messages = [next(c["value"] for c in row if c["field"] == "@message") for row in result["results"]]
        events = parse_events(messages)
        if len(events) >= wanted or time.monotonic() >= deadline:
            return events
        time.sleep(10)


# --- the run ------------------------------------------------------------------------------------


def principal_is_role_without_session(entity_id: str | None, role: str) -> bool:
    """True for arn:aws:sts::<account>:assumed-role/<role> and nothing longer (decision C4, seen in B5)."""
    return bool(entity_id) and re.fullmatch(rf"arn:aws:sts::\d{{12}}:assumed-role/{re.escape(role)}", entity_id) is not None


def verdict(item: dict, observed: dict, event: dict | None) -> dict:
    """The row with what was seen, and whether the response, the decision and the caller are as expected."""
    expected = item["expected"]
    seen_decision = event["decision"] if event else None
    caller_ok = event is None or principal_is_role_without_session(event["principal"], item["principal"])
    result = dict(item)
    result["observed"] = {**observed, "decision": seen_decision}
    if event:
        result["observed"].update({"reason": event["reason"], "determining_policies": event["determining_policies"], "principal": event["principal"]})
    result["passed"] = observed["response"] == expected["response"] and seen_decision == expected["decision"] and caller_ok
    return result


async def run(profile: str, planned: list[dict], endpoints: dict[str, str], logs: Any, connect: Callable[..., Any] = mcp_client.connect, wait: float = LOG_WAIT_SECONDS) -> list[dict]:
    """Make the calls of every row that is run and compare each with its expectation."""
    rows = [item for item in planned if "expected" in item]
    started = time.time()
    observed: dict[int, dict] = {}
    reaching: dict[str, list[dict]] = {}
    for gateway in ("cases", "live"):
        mine = [item for item in rows if item["gateway"] == gateway]
        if not mine:
            continue
        if all(item["expected"]["response"] == "iam_denied" for item in mine):
            for item in mine:
                observed[item["id"]] = await refused_connection(connect, endpoints[gateway], profile, gateway)
            continue
        async with connect(endpoints[gateway], profile, None, gateway) as client:
            for item in mine:
                observed[item["id"]] = await call(client, item)
                reaching.setdefault(gateway, []).append(item)
    events: dict[int, dict] = {}
    for gateway, items in reaching.items():
        found = read_events(logs, gateway, started, len(items), wait)
        if len(found) != len(items):
            raise MatrixFailed(f"{len(items)} calls on the {gateway} gateway, {len(found)} policy events in its log")
        events.update({item["id"]: event for item, event in zip(items, found)})
    out = []
    for item in planned:
        out.append(verdict(item, observed[item["id"]], events.get(item["id"])) if "expected" in item else item)
    return out


# --- the gateways and the report -------------------------------------------------------------------


def lookup_gateways() -> tuple[dict[str, str], dict[str, str]]:
    """({gateway kind: MCP endpoint}, {gateway kind: policy engine mode}) of the two lab gateways."""
    import boto3

    control = boto3.Session(profile_name=READ_PROFILE, region_name=REGION).client("bedrock-agentcore-control")
    endpoints: dict[str, str] = {}
    modes: dict[str, str] = {}
    for item in control.list_gateways()["items"]:
        match = re.fullmatch(r"rl-tools-(cases|live)", item["name"])
        if match:
            detail = control.get_gateway(gatewayIdentifier=item["gatewayId"])
            endpoints[match.group(1)] = mcp_client.check_endpoint(detail["gatewayUrl"], match.group(1))
            modes[match.group(1)] = (detail.get("policyEngineConfiguration") or {}).get("mode", "NONE")
    if set(endpoints) != {"cases", "live"}:
        raise MatrixFailed(f"found the gateways {sorted(endpoints)}, expected cases and live")
    return endpoints, modes


def mask_tree(value: Any) -> Any:
    """The same value with every string masked (agent.mcp_client.mask): account, gateway suffix, request id."""
    if isinstance(value, str):
        return mcp_client.mask(value)
    if isinstance(value, list):
        return [mask_tree(v) for v in value]
    if isinstance(value, dict):
        return {key: mask_tree(v) for key, v in value.items()}
    return value


def report(profile: str, caller: str, modes: dict[str, str], rows: list[dict]) -> dict:
    ran = [row for row in rows if "expected" in row]
    return mask_tree({
        "check": "B6 decision matrix against the live gateways",
        "date": dt.date.today().isoformat(),
        "profile": profile,
        "caller": caller,
        "modes": modes,
        "decisions_read_from": "the application log of the gateway (Policy evaluation completed / denied request)",
        "rows": rows,
        "summary": {"run": len(ran), "passed": sum(1 for r in ran if r["passed"]), "not_run": len(rows) - len(ran)},
    })


def save(document: dict, results: Path = mcp_client.RESULTS) -> Path:
    results.mkdir(parents=True, exist_ok=True)
    path = results / f"matrix-{document['date']}-{document['modes']['cases'].lower()}.json"
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", default="rl-triage", help="AWS profile that signs the calls (default: %(default)s)")
    parser.add_argument("--dry-run", action="store_true", help="print the rows and their expectations, with no AWS call")
    parser.add_argument("--cases-mode", choices=["LOG_ONLY", "ENFORCE"], default="LOG_ONLY", help="mode assumed by --dry-run for the cases gateway")
    parser.add_argument("--save", action="store_true", help="write the masked report to results/gateway/")
    args = parser.parse_args(argv)
    rows = matrix.load_rows()

    if args.dry_run:
        modes = {"cases": args.cases_mode, "live": "ENFORCE"}
        for item in plan_rows(rows, None, modes):
            print(f"row {item['id']:>2}  {item['principal']:<9} {item['gateway']:<5} {item['tool']:<12} -> decision {item['expected']['decision']}, response {item['expected']['response']}")
        return 0

    import boto3

    caller = boto3.Session(profile_name=args.profile, region_name=REGION).client("sts").get_caller_identity()["Arn"]
    principal = principal_of(caller)
    endpoints, modes = lookup_gateways()
    planned = plan_rows(rows, principal, modes)
    logs = boto3.Session(profile_name=READ_PROFILE, region_name=REGION).client("logs")
    try:
        result = asyncio.run(run(args.profile, planned, endpoints, logs))
    except MatrixFailed as exc:
        print(f"FAILED: {mcp_client.mask(str(exc))}", file=sys.stderr)
        return 1
    document = report(args.profile, caller, modes, result)
    for row in result:
        if "expected" in row:
            print(f"row {row['id']:>2}  {'PASS' if row['passed'] else 'FAIL'}  expected {row['expected']['decision']}/{row['expected']['response']}  observed {row['observed']['decision']}/{row['observed']['response']}")
    print(f"{document['summary']['passed']} of {document['summary']['run']} rows as expected, {document['summary']['not_run']} not run (other principals); cases mode {modes['cases']}")
    if args.save:
        print(f"saved {save(document).relative_to(REPO).as_posix()}")
    return 0 if document["summary"]["passed"] == document["summary"]["run"] else 1


if __name__ == "__main__":
    sys.exit(main())
