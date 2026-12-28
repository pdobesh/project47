"""MCP client of the tool gateways: SigV4-signed Streamable HTTP through mcp-proxy-for-aws (Phase A6).

    python -m agent.mcp_client --smoke [--profile rl-triage] [--endpoint URL] [--save]
    python -m agent.mcp_client --expect-denied --profile default [--endpoint URL] [--save]

--smoke lists the tools of the cases gateway and calls get_runbook once. It passes when the gateway
serves exactly the tools of gateway/tools.schema.json, each as cases___<tool> (decision T4), plus at
most the one tool of OPTIONAL_TOOLS, and the call returns {text, evidence_id, truncated} with
evidence_id equal to the sha256 of text (S2).

--expect-denied opens the same connection with another identity and passes only when IAM refuses it
(HTTP 401 or 403). Saved, it is the first IAM denial of results/gateway/ (PLAN.md, A6).

The endpoint comes from --endpoint or the variable RL_CASES_GATEWAY_URL; it is never in Git. In
infra/, `terraform output -json cases_gateway` prints it as gateway_url. It must be the cases gateway
in eu-north-1, so a signed request never goes anywhere else.

TLS: the proxy's HTTP client is httpx2, which does not read the AWS setting ca_bundle. The client
here is built with the profile's ca_bundle (or AWS_CA_BUNDLE), so it needs no SSL_CERT_FILE.

A report goes through mask() before it is printed or saved: the account ID, the gateway's ID suffix
and request IDs are replaced, then rl_common.redact runs (CLAUDE.md: nothing unredacted is committed).

boto3, httpx2, mcp and mcp_proxy_for_aws are imported where they are used: CI has none of them, and
the tests replace connect() with a fake.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import re
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from rl_common.errors import is_error
from rl_common.evidence import evidence_id
from rl_common.redact import redact_text

REPO = Path(__file__).resolve().parents[1]
TOOLS_SCHEMA = REPO / "gateway" / "tools.schema.json"
RESULTS = REPO / "results" / "gateway"

REGION = "eu-north-1"
SERVICE = "bedrock-agentcore"
ENDPOINT_ENV = "RL_CASES_GATEWAY_URL"
TARGET = "cases"
ENDPOINT = re.compile(
    r"https://(?P<gateway>rl-tools-cases-[a-z0-9]{10})\.gateway\.bedrock-agentcore\.eu-north-1\.amazonaws\.com/mcp"
)
# The live gateway (decision L1): the same tools under the target `live`, source exactly "live". The
# agent on the Runtime reaches it with its role's credentials; the cases gateway with a profile.
LIVE_TARGET = "live"
LIVE_ENDPOINT = re.compile(
    r"https://(?P<gateway>rl-tools-live-[a-z0-9]{10})\.gateway\.bedrock-agentcore\.eu-north-1\.amazonaws\.com/mcp"
)
# The one smoke call. The code sets source, never a model (CLAUDE.md). get_runbook reads only the
# runbook map packed with the function, so the call needs no evidence object.
SMOKE_TOOL = f"{TARGET}___get_runbook"
SMOKE_ARGUMENTS = {"source": "case:c001", "alert": "NodeFilesystemAlmostFull"}
RESULT_KEYS = {"text", "evidence_id", "truncated"}
DENIED = (401, 403)
# The gateways serve one MCP version (infra/variables.tf, mcp_version; decision T2). The client uses
# the initialize handshake ("legacy" in the SDK) and checks the version the gateway agrees to.
MCP_VERSION = "2025-11-25"

# Twelve digits that are not part of a longer word, so a hex hash is left alone.
_ACCOUNT = re.compile(r"(?<![0-9A-Za-z])\d{12}(?![0-9A-Za-z])")
_GATEWAY_ID = re.compile(r"\b(rl-tools-[a-z]+)-[a-z0-9]{10}\b")
_IPV4 = re.compile(r"(?<![0-9.])(?:\d{1,3}\.){3}\d{1,3}(?![0-9]|\.[0-9])")
_REQUEST_ID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
# Every evidence text of the live tool names its node: the instance ID (17 hex digits, 8 in an old one)
# in the header, the host name in the first line of the output.
_INSTANCE_ID = re.compile(r"(?<![0-9A-Za-z])i-(?:[0-9a-f]{17}|[0-9a-f]{8})(?![0-9A-Za-z])")
_HOST_NAME = re.compile(r"(?<![0-9A-Za-z])ip(?:-\d{1,3}){4}(?![0-9A-Za-z])")


class CheckFailed(Exception):
    """The gateway answered, but not the way the checkpoint requires."""


def check_endpoint(url: str | None, kind: str = TARGET) -> str:
    """The URL if it is the gateway of this kind ("cases", the default, or "live") in eu-north-1,
    else ValueError."""
    if not url:
        raise ValueError(f"no endpoint: pass --endpoint or set {ENDPOINT_ENV}")
    pattern = {TARGET: ENDPOINT, LIVE_TARGET: LIVE_ENDPOINT}[kind]
    if not pattern.fullmatch(url):
        raise ValueError(
            f"the endpoint must be https://rl-tools-{kind}-<id>.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
        )
    return url


def expected_tools(schema_path: Path = TOOLS_SCHEMA, target: str = TARGET) -> list[str]:
    """The names a gateway serves: <target>___<tool> for every tool of the schema file."""
    tools = json.loads(schema_path.read_text(encoding="utf-8"))["tools"]
    return sorted(f"{target}___{tool['name']}" for tool in tools)


# Brief 8 (project48, Phase 4) adds the target `proposal` to both gateways, and its Cedar permits show
# its one tool to rl-triage on the cases gateway and to rl-agent on the live one. Only the code calls
# it, when the operator asks (agent.submit); the model is never offered it: the model's tools come from
# gateway/tools.schema.json, not from the gateway's list. The list check accepts this one name besides
# the gateway's own tools, and nothing else.
OPTIONAL_TOOLS = ("proposal___submit_proposal",)


def tool_list_problem(names: list[str], target: str = TARGET) -> str | None:
    """None if names are exactly the gateway's own tools, with or without OPTIONAL_TOOLS; else why not."""
    expected = expected_tools(target=target)
    if len(names) == len(set(names)) and set(expected) <= set(names) <= set(expected) | set(OPTIONAL_TOOLS):
        return None
    return f"tools {sorted(names)}, expected {expected} and at most {list(OPTIONAL_TOOLS)}"


def mask(text: str) -> str:
    """Text that may go into Git: no account ID, gateway suffix, request ID, IPv4 address, EC2 instance ID
    or EC2 host name, and redacted.

    Request IDs go first: the last group of one can be twelve digits, which the account rule would
    take, leaving the rest of the ID in the text. A host name keeps its domain, which holds only the region.
    """
    text = _REQUEST_ID.sub("<request-id>", text)
    text = _GATEWAY_ID.sub(r"\1-<suffix>", text)
    text = _ACCOUNT.sub("<account>", text)
    text = _IPV4.sub("<ip>", text)  # evidence quotes node addresses; no address goes into Git
    text = _INSTANCE_ID.sub("<instance-id>", text)
    text = _HOST_NAME.sub("<host-name>", text)  # ip-10-0-1-23 is the private address of the node
    return redact_text(text)


def result_body(result: Any) -> dict:
    """The tool function's body from an MCP CallToolResult: structured content, or one JSON text."""
    texts = [block.text for block in result.content if getattr(block, "type", None) == "text"]
    if getattr(result, "is_error", False):
        raise CheckFailed(f"the gateway marked the call as an error: {' '.join(texts)[:500]}")
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict) and structured:
        return structured
    if len(texts) != 1:
        raise CheckFailed(f"expected one text block, got {len(texts)}")
    try:
        body = json.loads(texts[0])
    except json.JSONDecodeError as exc:
        raise CheckFailed(f"the text block is not JSON: {exc}") from None
    if not isinstance(body, dict):
        raise CheckFailed("the text block is not a JSON object")
    return body


def check_body(body: dict) -> dict:
    """What the smoke report keeps of a tool result, after checking its shape and evidence ID."""
    if is_error(body):
        raise CheckFailed(f"the tool returned an error: {body}")
    if set(body) != RESULT_KEYS:
        raise CheckFailed(f"result keys {sorted(body)}, expected {sorted(RESULT_KEYS)}")
    text = body["text"]
    if not isinstance(text, str) or not isinstance(body["truncated"], bool):
        raise CheckFailed("text must be a string and truncated a boolean")
    if body["evidence_id"] != evidence_id(text):
        raise CheckFailed("evidence_id is not the sha256 of text")
    return {
        "evidence_id": body["evidence_id"],
        "evidence_id_matches_text": True,
        "truncated": body["truncated"],
        "chars": len(text),
        "first_line": text.split("\n", 1)[0],
    }


def rpc_error(exc: BaseException) -> tuple[int, str] | None:
    """(code, message) of the first JSON-RPC error inside exc, its exception groups or causes.

    The SDK raises MCPError (code, message); anyio may wrap it in exception groups.
    """
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        code, message = getattr(current, "code", None), getattr(current, "message", None)
        if isinstance(code, int) and isinstance(message, str):
            return code, message
        stack.extend(getattr(current, "exceptions", ()) or ())
        stack.extend(e for e in (current.__cause__, current.__context__) if e is not None)
    return None


def status_recorder(refused: list[int]) -> Callable[[Any], Any]:
    """A response hook that appends the status of every 401 or 403 response to refused.

    The gateway answers a refused identity with HTTP 403 and a JSON-RPC error of its own (code
    -32002, which MCP also uses for other errors), and the SDK's exception keeps only the latter.
    The status is what tells an IAM refusal from any other failure.
    """

    async def record(response: Any) -> None:
        if response.status_code in DENIED:
            refused.append(response.status_code)

    return record


def http_client_factory(cafile: str | None, refused: list[int] | None = None) -> Callable[..., Any]:
    """A factory with the signature the MCP SDK expects, verifying TLS with the profile's CA bundle.

    With refused, every 401 or 403 response is recorded there (status_recorder).
    """
    import ssl

    import httpx2

    verify: Any = ssl.create_default_context(cafile=cafile) if cafile else True
    hooks = {"response": [status_recorder(refused)]} if refused is not None else {}

    def factory(headers: dict[str, str] | None = None, timeout: Any = None, auth: Any = None) -> Any:
        kwargs: dict[str, Any] = {
            "timeout": timeout or httpx2.Timeout(30.0, read=300.0),
            "verify": verify,
            "event_hooks": {name: list(funcs) for name, funcs in hooks.items()},
        }
        if headers is not None:
            kwargs["headers"] = headers
        if auth is not None:
            kwargs["auth"] = auth
        return httpx2.AsyncClient(**kwargs)

    return factory


def caller_of(profile: str) -> str:
    """The ARN the profile signs as, from sts:GetCallerIdentity."""
    import boto3

    return boto3.Session(profile_name=profile, region_name=REGION).client("sts").get_caller_identity()["Arn"]


@asynccontextmanager
async def connect(endpoint: str, profile: str | None, refused: list[int] | None = None, kind: str = TARGET) -> AsyncIterator[Any]:
    """An entered mcp.Client for the endpoint, signing every request as the profile. Without a
    profile, as the default credential chain: the role of the Runtime.

    With refused, the status of every 401 or 403 response is appended to it.
    """
    import boto3
    import botocore.session
    from mcp import Client
    from mcp_proxy_for_aws.client import aws_iam_streamablehttp_client

    core = botocore.session.Session(profile=profile)
    credentials = boto3.Session(botocore_session=core, region_name=REGION).get_credentials()
    if credentials is None:
        raise ValueError(f"profile {profile or 'default chain'} has no credentials")
    transport = aws_iam_streamablehttp_client(
        check_endpoint(endpoint, kind),
        aws_service=SERVICE,
        aws_region=REGION,
        credentials=credentials,
        httpx_client_factory=http_client_factory(core.get_config_variable("ca_bundle"), refused),
    )
    async with Client(transport, mode="legacy") as client:
        yield client


def _base(kind: str, endpoint: str, profile: str, caller: str) -> dict:
    match = ENDPOINT.fullmatch(endpoint)
    return {
        "check": kind,
        "date": dt.date.today().isoformat(),
        "profile": profile,
        "caller": mask(caller),
        "gateway": mask(match.group("gateway") if match else endpoint),
        "region": REGION,
    }


async def smoke(endpoint: str, profile: str, caller: str) -> dict:
    """List the tools, call get_runbook once and check both against the checkpoint of A6."""
    report = _base("A6 smoke test: two tools listed, get_runbook returns a text with its evidence ID", endpoint, profile, caller)
    async with connect(endpoint, profile) as client:
        report["protocol_version"] = getattr(client, "protocol_version", None)
        if report["protocol_version"] != MCP_VERSION:
            raise CheckFailed(f"protocol version {report['protocol_version']}, expected {MCP_VERSION}")
        listed = await client.list_tools()
        names = sorted(tool.name for tool in listed.tools)
        report["tools"] = names
        problem = tool_list_problem(names)
        if problem:
            raise CheckFailed(problem)
        result = await client.call_tool(SMOKE_TOOL, dict(SMOKE_ARGUMENTS))
    report["call"] = {"tool": SMOKE_TOOL, "arguments": dict(SMOKE_ARGUMENTS)}
    report["result"] = check_body(result_body(result))
    report["result"]["first_line"] = mask(report["result"]["first_line"])
    report["passed"] = True
    return report


async def expect_denied(endpoint: str, profile: str, caller: str) -> dict:
    """Open the connection as the profile; pass only when the gateway refuses it with 401 or 403."""
    report = _base("A6 IAM denial: an identity without bedrock-agentcore:InvokeGateway on the cases gateway", endpoint, profile, caller)
    refused: list[int] = []
    try:
        async with connect(endpoint, profile, refused) as client:
            await client.list_tools()
    except Exception as exc:  # noqa: BLE001 - the refusal arrives wrapped in exception groups
        if not refused:
            raise
        error = rpc_error(exc)
        report["refused_at"] = "initialize, the first request of the MCP connection"
        report["http_status"] = refused[0]
        report["refused_requests"] = len(refused)
        report["jsonrpc_error"] = {"code": error[0], "message": mask(error[1])} if error else None
        report["passed"] = True
        return report
    raise CheckFailed(f"profile {profile} was not refused: it listed the tools")


def save(report: dict, results: Path = RESULTS) -> Path:
    """Write the masked report as results/gateway/<kind>-<date>.json and return the path."""
    kind = "smoke" if "smoke" in report["check"] else "iam-denial"
    results.mkdir(parents=True, exist_ok=True)
    path = results / f"{kind}-{report['date']}.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--smoke", action="store_true", help="list the tools and call get_runbook once")
    mode.add_argument("--expect-denied", action="store_true", help="pass only if IAM refuses the profile")
    parser.add_argument("--profile", default="rl-triage", help="AWS profile that signs (default: %(default)s)")
    parser.add_argument("--endpoint", default=os.environ.get(ENDPOINT_ENV), help=f"gateway URL (default: ${ENDPOINT_ENV})")
    parser.add_argument("--save", action="store_true", help="write the masked report to results/gateway/")
    args = parser.parse_args(argv)

    try:
        endpoint = check_endpoint(args.endpoint)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    check = expect_denied if args.expect_denied else smoke
    try:
        report = asyncio.run(check(endpoint, args.profile, caller_of(args.profile)))
    except CheckFailed as exc:
        print(f"FAILED: {mask(str(exc))}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if args.save:
        print(f"saved {save(report).relative_to(REPO).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
