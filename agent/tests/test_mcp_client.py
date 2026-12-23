"""agent/mcp_client.py without AWS, network, boto3 or the MCP SDK: connect() is replaced by a fake."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent import mcp_client
from rl_common.evidence import evidence_id

URL = "https://rl-tools-cases-abcde12345.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
CALLER = "arn:aws:sts::111122223333:assumed-role/rl-triage/botocore-session-1"
RUNBOOK = "Runbook for alert NodeFilesystemAlmostFull\nURL: https://example.invalid/runbook.md\n\nSteps."


def body(text: str = RUNBOOK) -> dict:
    return {"text": text, "evidence_id": evidence_id(text), "truncated": False}


def text_result(payload: object, is_error: bool = False, structured: object = None) -> SimpleNamespace:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], is_error=is_error, structured_content=structured)


class FakeClient:
    def __init__(self, tools: list[str], result: object, protocol_version: str = "2025-11-25") -> None:
        self.tools = tools
        self.result = result
        self.protocol_version = protocol_version
        self.calls: list[tuple[str, dict]] = []

    async def list_tools(self) -> SimpleNamespace:
        return SimpleNamespace(tools=[SimpleNamespace(name=name) for name in self.tools])

    async def call_tool(self, name: str, arguments: dict) -> object:
        self.calls.append((name, arguments))
        return self.result


def use_client(
    monkeypatch: pytest.MonkeyPatch,
    client: object = None,
    error: BaseException | None = None,
    statuses: tuple[int, ...] = (),
) -> list:
    """Replace connect(): it records the 401/403 statuses given, then raises error or yields client."""
    opened: list[tuple[str, str]] = []

    @asynccontextmanager
    async def fake_connect(endpoint: str, profile: str | None, refused: list[int] | None = None, kind: str = "cases"):
        opened.append((endpoint, profile))
        if refused is not None:
            refused.extend(statuses)
        if error is not None:
            raise error
        yield client

    monkeypatch.setattr(mcp_client, "connect", fake_connect)
    return opened


class RpcError(Exception):
    """The shape of the SDK's MCPError: .code and .message."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# What the cases gateway answered an identity without InvokeGateway (HTTP 403, A6 live run).
GATEWAY_DENIAL = RpcError(-32002, "Authorization error - Insufficient permissions")
DENIAL = (
    "User: arn:aws:iam::111122223333:user/reader is not authorized to perform: "
    "bedrock-agentcore:InvokeGateway on resource: arn:aws:bedrock-agentcore:eu-north-1:111122223333:"
    "gateway/rl-tools-cases-abcde12345 (Request ID: 11111111-2222-3333-4444-555555555555)"
)


# --- endpoint -------------------------------------------------------------------------------------

def test_the_cases_gateway_in_eu_north_1_is_accepted():
    assert mcp_client.check_endpoint(URL) == URL


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        URL.replace("https://", "http://"),
        URL.replace("eu-north-1", "eu-west-1"),
        URL.replace("rl-tools-cases-", "rl-tools-live-"),
        URL.replace("rl-tools-cases-abcde12345", "other-gateway-abcde12345"),
        URL + "/extra",
        URL.replace(".amazonaws.com", ".amazonaws.com.example.net"),
        "https://example.com/mcp",
    ],
)
def test_any_other_endpoint_is_refused_before_anything_is_signed(url):
    with pytest.raises(ValueError):
        mcp_client.check_endpoint(url)


def test_main_refuses_a_bad_endpoint_with_exit_2(monkeypatch, capsys):
    monkeypatch.setattr(mcp_client, "caller_of", lambda profile: pytest.fail("no AWS call for a bad endpoint"))
    assert mcp_client.main(["--smoke", "--endpoint", "https://example.com/mcp"]) == 2
    assert "endpoint must be" in capsys.readouterr().err


# --- tools and results ----------------------------------------------------------------------------

def test_the_expected_tools_are_the_schema_file_under_the_target_prefix():
    assert mcp_client.expected_tools() == ["cases___get_evidence", "cases___get_runbook"]


@pytest.mark.parametrize("target", ["cases", "live"])
def test_the_gateway_s_own_tools_pass_with_or_without_the_brief_8_proposal_tool(target):
    own = mcp_client.expected_tools(target=target)
    assert mcp_client.tool_list_problem(own, target) is None
    assert mcp_client.tool_list_problem(own + ["proposal___submit_proposal"], target) is None


@pytest.mark.parametrize(
    "names",
    [
        [],
        ["proposal___submit_proposal"],
        ["cases___get_evidence", "proposal___submit_proposal"],
        ["cases___get_evidence", "cases___get_runbook", "proposal___other_tool"],
        ["cases___get_evidence", "cases___get_runbook", "proposal___submit_proposal", "cases___run_command"],
        ["cases___get_evidence", "cases___get_runbook", "submit_proposal"],
        ["cases___get_evidence", "cases___get_runbook", "live___submit_proposal"],
        ["cases___get_evidence", "cases___get_runbook", "proposal___submit_proposal", "proposal___submit_proposal"],
        ["live___get_evidence", "live___get_runbook"],
    ],
)
def test_any_other_tool_list_is_a_problem(names):
    assert mcp_client.tool_list_problem(names) is not None


def test_a_result_body_comes_from_its_one_json_text_block():
    assert mcp_client.result_body(text_result(body())) == body()


def test_structured_content_is_preferred_when_the_gateway_sends_it():
    assert mcp_client.result_body(text_result("not json", structured=body())) == body()


@pytest.mark.parametrize(
    "result",
    [
        text_result(body(), is_error=True),
        text_result("not json"),
        text_result([1, 2]),
        SimpleNamespace(content=[], is_error=False, structured_content=None),
        SimpleNamespace(content=[SimpleNamespace(type="text", text="{}")] * 2, is_error=False, structured_content=None),
    ],
)
def test_a_result_that_is_not_one_body_fails_the_check(result):
    with pytest.raises(mcp_client.CheckFailed):
        mcp_client.result_body(result)


def test_a_good_body_keeps_its_evidence_id_and_first_line():
    kept = mcp_client.check_body(body())
    assert kept == {
        "evidence_id": evidence_id(RUNBOOK),
        "evidence_id_matches_text": True,
        "truncated": False,
        "chars": len(RUNBOOK),
        "first_line": "Runbook for alert NodeFilesystemAlmostFull",
    }


@pytest.mark.parametrize(
    "bad",
    [
        {**body(), "evidence_id": "0" * 64},
        {**body(), "extra": 1},
        {"text": RUNBOOK, "evidence_id": evidence_id(RUNBOOK)},
        {**body(), "truncated": "no"},
        {"error": "not_found", "retryable": False},
    ],
)
def test_a_body_with_a_wrong_id_shape_or_an_error_fails_the_check(bad):
    with pytest.raises(mcp_client.CheckFailed):
        mcp_client.check_body(bad)


# --- smoke ----------------------------------------------------------------------------------------

def test_smoke_lists_two_tools_and_calls_get_runbook_once_with_source_set_by_code(monkeypatch):
    client = FakeClient(["cases___get_runbook", "cases___get_evidence"], text_result(body()))
    opened = use_client(monkeypatch, client)
    report = asyncio.run(mcp_client.smoke(URL, "rl-triage", CALLER))
    assert opened == [(URL, "rl-triage")]
    assert client.calls == [("cases___get_runbook", {"source": "case:c001", "alert": "NodeFilesystemAlmostFull"})]
    assert report["passed"] is True
    assert report["tools"] == ["cases___get_evidence", "cases___get_runbook"]
    assert report["protocol_version"] == "2025-11-25"
    assert report["caller"] == "arn:aws:sts::<account>:assumed-role/rl-triage/botocore-session-1"
    assert report["gateway"] == "rl-tools-cases-<suffix>"
    assert report["result"]["evidence_id_matches_text"] is True


@pytest.mark.parametrize(
    "tools",
    [["cases___get_runbook"], ["cases___get_evidence", "cases___get_runbook", "cases___run_command"], ["get_evidence", "get_runbook"]],
)
def test_smoke_fails_on_any_other_tool_list_before_calling_a_tool(monkeypatch, tools):
    client = FakeClient(tools, text_result(body()))
    use_client(monkeypatch, client)
    with pytest.raises(mcp_client.CheckFailed):
        asyncio.run(mcp_client.smoke(URL, "rl-triage", CALLER))
    assert client.calls == []


def test_smoke_passes_when_the_gateway_also_serves_the_brief_8_proposal_tool(monkeypatch):
    served = mcp_client.expected_tools() + ["proposal___submit_proposal"]
    client = FakeClient(served, text_result(body()))
    use_client(monkeypatch, client)
    report = asyncio.run(mcp_client.smoke(URL, "rl-triage", CALLER))
    assert report["passed"] is True and report["tools"] == sorted(served)
    assert client.calls == [(mcp_client.SMOKE_TOOL, mcp_client.SMOKE_ARGUMENTS)]


def test_smoke_fails_on_another_protocol_version_before_listing(monkeypatch):
    client = FakeClient(mcp_client.expected_tools(), text_result(body()), protocol_version="2026-07-28")
    use_client(monkeypatch, client)
    with pytest.raises(mcp_client.CheckFailed, match="protocol version"):
        asyncio.run(mcp_client.smoke(URL, "rl-triage", CALLER))
    assert client.calls == []


def test_the_client_version_is_the_version_of_the_gateways():
    variables = (mcp_client.REPO / "infra" / "variables.tf").read_text(encoding="utf-8")
    block = variables.split('variable "mcp_version"', 1)[1].split("\n}", 1)[0]
    assert re.search(r'default\s*=\s*"([^"]+)"', block).group(1) == mcp_client.MCP_VERSION


def test_smoke_fails_when_the_evidence_id_does_not_match(monkeypatch):
    use_client(monkeypatch, FakeClient(mcp_client.expected_tools(), text_result({**body(), "evidence_id": "f" * 64})))
    with pytest.raises(mcp_client.CheckFailed):
        asyncio.run(mcp_client.smoke(URL, "rl-triage", CALLER))


# --- denial ---------------------------------------------------------------------------------------

@pytest.mark.parametrize(
    "error",
    [
        GATEWAY_DENIAL,
        ExceptionGroup("task group", [ValueError("other"), GATEWAY_DENIAL]),
        ExceptionGroup("outer", [ExceptionGroup("inner", [GATEWAY_DENIAL])]),
    ],
)
def test_the_json_rpc_error_is_found_inside_exception_groups(error):
    assert mcp_client.rpc_error(error) == (-32002, "Authorization error - Insufficient permissions")


def test_the_json_rpc_error_is_found_behind_a_cause():
    try:
        try:
            raise GATEWAY_DENIAL
        except RpcError as inner:
            raise RuntimeError("connection failed") from inner
    except RuntimeError as outer:
        assert mcp_client.rpc_error(outer) == (-32002, "Authorization error - Insufficient permissions")


def test_an_error_without_a_json_rpc_error_has_none():
    assert mcp_client.rpc_error(ExceptionGroup("g", [TimeoutError("read timed out")])) is None


def test_the_status_recorder_keeps_only_401_and_403():
    refused: list[int] = []
    record = mcp_client.status_recorder(refused)
    for status in (200, 202, 400, 401, 403, 404, 500):
        asyncio.run(record(SimpleNamespace(status_code=status)))
    assert refused == [401, 403]


def test_the_http_client_carries_the_recorder_and_the_ca_bundle():
    httpx2 = pytest.importorskip("httpx2", reason="the live client packages are not in CI")
    refused: list[int] = []
    client = mcp_client.http_client_factory(None, refused)(headers={"x-test": "1"}, auth=None)
    assert [hook.__name__ for hook in client.event_hooks["response"]] == ["record"]
    assert client.headers["x-test"] == "1"
    assert isinstance(client, httpx2.AsyncClient)
    assert mcp_client.http_client_factory(None)().event_hooks["response"] == []


def test_expect_denied_records_status_and_the_gateways_error(monkeypatch):
    use_client(monkeypatch, error=ExceptionGroup("task group", [GATEWAY_DENIAL]), statuses=(403,))
    report = asyncio.run(mcp_client.expect_denied(URL, "default", "arn:aws:iam::111122223333:user/reader"))
    assert report["passed"] is True
    assert report["http_status"] == 403
    assert report["refused_requests"] == 1
    assert report["jsonrpc_error"] == {"code": -32002, "message": "Authorization error - Insufficient permissions"}
    assert report["caller"] == "arn:aws:iam::<account>:user/reader"
    assert report["gateway"] == "rl-tools-cases-<suffix>"


def test_expect_denied_masks_the_message_of_the_refusal(monkeypatch):
    use_client(monkeypatch, error=RpcError(403, "HTTP 403 Forbidden: " + DENIAL), statuses=(403,))
    message = asyncio.run(mcp_client.expect_denied(URL, "default", CALLER))["jsonrpc_error"]["message"]
    assert "111122223333" not in message and "abcde12345" not in message and "11111111-2222" not in message
    assert "InvokeGateway" in message


def test_expect_denied_fails_when_the_profile_gets_in(monkeypatch):
    use_client(monkeypatch, FakeClient(mcp_client.expected_tools(), text_result(body())))
    with pytest.raises(mcp_client.CheckFailed):
        asyncio.run(mcp_client.expect_denied(URL, "default", CALLER))


@pytest.mark.parametrize("error", [TimeoutError("read timed out"), GATEWAY_DENIAL, RpcError(-32601, "Method not found")])
def test_expect_denied_does_not_take_a_failure_without_a_401_or_403_for_a_refusal(monkeypatch, error):
    use_client(monkeypatch, error=error)
    with pytest.raises(type(error)):
        asyncio.run(mcp_client.expect_denied(URL, "default", CALLER))


# --- mask and save --------------------------------------------------------------------------------

def test_mask_replaces_account_gateway_suffix_request_id_and_secrets():
    masked = mcp_client.mask(DENIAL + " password=hunter2 owner@example.com")
    assert "111122223333" not in masked
    assert "abcde12345" not in masked
    assert "11111111-2222" not in masked
    assert "hunter2" not in masked and "owner@example.com" not in masked
    assert masked.count("<account>") == 2


@pytest.mark.parametrize("text", ["aws-go-sdk-1797360298469759700", "4f9e" + "111122223333" + "ab" * 24])
def test_mask_leaves_longer_digit_runs_and_hashes_alone(text):
    assert mcp_client.mask(text) == text


@pytest.mark.parametrize(
    "text, expected",
    [
        ("instance i-0aaa1111bbbb2222c status Success", "instance <instance-id> status Success"),
        ("`i-0aaa1111`, i-0bbb2222.", "`<instance-id>`, <instance-id>."),
        ("assumed-role/lab-node/i-0aaa1111bbbb2222c is not authorized", "assumed-role/lab-node/<instance-id> is not authorized"),
        ("profile node_disk on ip-10-0-1-23", "profile node_disk on <host-name>"),
        ("on ip-10-0-1-23.eu-north-1.compute.internal.", "on <host-name>.eu-north-1.compute.internal."),
        ("ip-172-31-255-4 kernel: Out of memory", "<host-name> kernel: Out of memory"),
        ("/var/lib/kubelet/pods/11111111-2222-3333-4444-555555555555/volumes", "/var/lib/kubelet/pods/<request-id>/volumes"),
    ],
)
def test_mask_hides_what_names_a_node(text, expected):
    assert mcp_client.mask(text) == expected
    assert mcp_client.mask(expected) == expected


@pytest.mark.parametrize(
    "text",
    [
        evidence_id(RUNBOOK),
        "f1292376d5c3bbbc783717d99685ec75fb00038f",  # a git SHA
        "20261223T140557Z-NodeFilesystemAlmostFull",  # a run ID
        "rl-triage-20261222T152519Z-info-b8959e59290a41899ecc6383709ce656",  # a session ID
        "2026.12.23-6",  # a release
        "amazon.nova-lite-v1:0",
        "6.8.0-1018-aws",  # a kernel version
        "project43-node",
        "ami-0aaa1111bbbb2222c",
        "i-0aaa1111b",  # neither 8 nor 17 digits
        "zip-1-2-3-4",
        "ip-10-0-1",
    ],
)
def test_mask_leaves_what_a_record_is_used_for_alone(text):
    assert mcp_client.mask(text) == text


def test_save_writes_one_masked_file_per_kind_and_date(tmp_path):
    report = {"check": "A6 smoke test: x", "date": "2026-12-15", "passed": True}
    path = mcp_client.save(report, tmp_path)
    assert path.name == "smoke-2026-12-15.json"
    assert json.loads(path.read_text(encoding="utf-8")) == report
    assert b"\r\n" not in path.read_bytes()
    denial = mcp_client.save({"check": "A6 IAM denial: x", "date": "2026-12-15"}, tmp_path)
    assert denial.name == "iam-denial-2026-12-15.json"


# The guard for the public repository: whatever is saved under results/gateway/ is already masked.
@pytest.mark.parametrize("path", sorted(mcp_client.RESULTS.glob("*.json")), ids=lambda p: p.name)
def test_saved_gateway_results_hold_no_account_gateway_id_or_request_id(path: Path):
    text = path.read_text(encoding="utf-8")
    assert not re.search(r"(?<![0-9A-Za-z])\d{12}(?![0-9A-Za-z])", text), "an account ID"
    assert not re.search(r"rl-tools-[a-z]+-[a-z0-9]{10}\b", text), "a gateway ID"
    assert not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", text, re.I), "a request ID"
    assert mcp_client.mask(text) == text


def test_the_module_imports_none_of_the_live_packages_at_load_time():
    """CI has no boto3 or MCP SDK; only the functions that talk to AWS import them."""
    source = Path(mcp_client.__file__).read_text(encoding="utf-8")
    top_level = [line for line in source.splitlines() if re.match(r"(import|from) ", line)]
    assert not [line for line in top_level if re.match(r"(import|from) (boto3|botocore|httpx2|mcp|mcp_proxy_for_aws)\b", line)]


def test_mask_hides_an_ip_address_at_the_end_of_a_sentence():
    assert "54.1.2.3" not in mcp_client.mask("answered from 54.1.2.3.")
    assert "10.0.0.1" not in mcp_client.mask("node 10.0.0.1/24, then")
