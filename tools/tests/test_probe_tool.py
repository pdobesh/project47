"""Tests of the Phase A1 probe with fake AWS clients: no boto3, no AWS, no network."""

import argparse
import importlib.util
import sys
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("probe_tool", Path(__file__).resolve().parent.parent / "probe_ai.py")
probe = importlib.util.module_from_spec(SPEC)
sys.modules["probe_tool"] = probe
SPEC.loader.exec_module(probe)

ACCOUNT = "444455556666"
ARGS = argparse.Namespace(model=probe.DEFAULT_MODEL, quota_name=probe.DEFAULT_QUOTA_NAME)
NOVA_QUOTAS = [
    {"QuotaName": "On-demand model inference requests per minute for Amazon Nova Lite", "Value": 100.0, "Adjustable": True},
    {"QuotaName": "Cross-region model inference tokens per minute for Amazon Nova Lite", "Value": 0.0, "Adjustable": True},
    {"QuotaName": "On-demand model inference requests per minute for Amazon Nova Pro", "Value": 0.0, "Adjustable": True},
    # Names as a real account lists them (2026-12-15): 0 is the normal value for provisioned throughput.
    {"QuotaName": "Model units per provisioned model for the 300k context length variant for Amazon Nova Lite", "Value": 0.0, "Adjustable": True},
    {"QuotaName": "Model units per provisioned model for the 24k context length variant for Amazon Nova Lite ", "Value": 0.0, "Adjustable": True},
    {"QuotaName": "On-demand model inference tokens per minute for Amazon Nova Lite", "Value": 200000.0, "Adjustable": False},
]


class FakeError(Exception):
    def __init__(self, code, message="refused"):
        super().__init__(message)
        self.response = {"Error": {"Code": code, "Message": message}, "ResponseMetadata": {"HTTPStatusCode": 400, "RequestId": "req-1"}}


class Fakes:
    """Every client the probe uses, with a log of the calls that change something."""

    def __init__(self, quotas=NOVA_QUOTAS, converse_error=None, gateway_end="READY", fail_delete_gateway=False):
        self.quotas, self.converse_error = quotas, converse_error
        self.gateway_end, self.fail_delete_gateway = gateway_end, fail_delete_gateway
        self.log = []
        self.gateways = {}
        self.engines = {}
        self.roles = set()

    def client(self, service):
        return self

    # sts
    def get_caller_identity(self):
        return {"Account": ACCOUNT, "Arn": f"arn:aws:iam::{ACCOUNT}:user/admin"}

    # service-quotas
    def get_paginator(self, name):
        assert name == "list_service_quotas"
        return self

    def paginate(self, ServiceCode):
        assert ServiceCode == "bedrock"
        return [{"Quotas": self.quotas}]

    # bedrock-runtime
    def converse(self, **kwargs):
        if self.converse_error:
            raise FakeError(self.converse_error)
        return {"output": {"message": {"content": [{"text": "ready"}]}}, "stopReason": "end_turn",
                "usage": {"inputTokens": 12, "outputTokens": 2}, "metrics": {"latencyMs": 300}}

    # accessanalyzer
    def check_access_not_granted(self, policyDocument, access, policyType):
        return {"result": "PASS" if "rl-tools-live" in access[0]["resources"][0] else "FAIL", "message": ""}

    # iam
    def create_role(self, RoleName, **kwargs):
        self.log.append(("create_role", RoleName))
        self.roles.add(RoleName)
        return {"Role": {"Arn": f"arn:aws:iam::{ACCOUNT}:role/rl/{RoleName}"}}

    def delete_role(self, RoleName):
        self.log.append(("delete_role", RoleName))
        self.roles.discard(RoleName)

    # bedrock-agentcore-control
    def create_gateway(self, name, **kwargs):
        self.log.append(("create_gateway", name))
        if kwargs.get("protocolConfiguration", {}).get("mcp", {}).get("supportedVersions") == [probe.IMPOSSIBLE_MCP_VERSION]:
            raise FakeError("ValidationException", "supportedVersions must be one of [2025-03-26, 2025-06-18]")
        gid = f"{name}-x1y2z3"
        self.gateways[gid] = ["CREATING", self.gateway_end]
        return {"gatewayId": gid, "status": "CREATING"}

    def get_gateway(self, gatewayIdentifier):
        states = self.gateways.get(gatewayIdentifier)
        if states is None:
            raise FakeError("ResourceNotFoundException")
        status = states.pop(0) if len(states) > 1 else states[0]
        return {"gatewayId": gatewayIdentifier, "status": status, "gatewayUrl": "https://gw.example",
                "protocolConfiguration": {"mcp": {"supportedVersions": ["2025-03-26"]}}, "ResponseMetadata": {}}

    def delete_gateway(self, gatewayIdentifier):
        self.log.append(("delete_gateway", gatewayIdentifier))
        if self.fail_delete_gateway:
            raise FakeError("AccessDeniedException")
        del self.gateways[gatewayIdentifier]

    def create_policy_engine(self, name, **kwargs):
        self.log.append(("create_policy_engine", name))
        eid = f"{name}-p9q8r7"
        self.engines[eid] = ["CREATING", "ACTIVE"]
        return {"policyEngineId": eid, "status": "CREATING"}

    def get_policy_engine(self, policyEngineId):
        states = self.engines.get(policyEngineId)
        if states is None:
            raise FakeError("ResourceNotFoundException")
        status = states.pop(0) if len(states) > 1 else states[0]
        return {"policyEngineId": policyEngineId, "status": status, "ResponseMetadata": {}}

    def delete_policy_engine(self, policyEngineId):
        self.log.append(("delete_policy_engine", policyEngineId))
        del self.engines[policyEngineId]


def run(fakes, capsys):
    code = probe.run(fakes.client, ARGS, probe.Out(), sleep=lambda seconds: None, suffix="abc123")
    return code, capsys.readouterr().out


def test_full_run_creates_and_deletes_everything(capsys):
    fakes = Fakes()
    code, out = run(fakes, capsys)
    assert code == 0, out
    assert fakes.gateways == {} and fakes.engines == {} and fakes.roles == set()
    assert ("create_gateway", "rl-probe-abc123") in fakes.log
    assert "ID rl-probe-abc123-x1y2z3: is '<name>-<suffix>'" in out
    assert "supportedVersions must be one of" in out
    assert "workload identity: none" in out


def test_account_id_never_printed(capsys):
    _, out = run(Fakes(), capsys)
    assert ACCOUNT not in out
    assert "<ACCOUNT_ID>" in out


def test_gateways_go_before_the_role(capsys):
    fakes = Fakes()
    run(fakes, capsys)
    deletes = [call for call, _ in fakes.log if call.startswith("delete_")]
    assert deletes == ["delete_gateway", "delete_policy_engine", "delete_role"]


def test_zero_quota_stops_before_anything_is_created(capsys):
    quotas = [{"QuotaName": "On-demand model inference requests per minute for Amazon Nova Lite", "Value": 0.0}]
    fakes = Fakes(quotas=quotas)
    with pytest.raises(probe.Stop):
        run(fakes, capsys)
    assert fakes.log == []


def test_throttled_first_call_stops_before_anything_is_created(capsys):
    fakes = Fakes(converse_error="ThrottlingException")
    with pytest.raises(probe.Stop):
        run(fakes, capsys)
    assert fakes.log == []


def test_other_converse_error_is_a_failure_and_the_run_goes_on(capsys):
    fakes = Fakes(converse_error="AccessDeniedException")
    code, out = run(fakes, capsys)
    assert code == 1
    assert "AccessDeniedException: refused (HTTP 400, request req-1)" in out
    assert fakes.roles == set() and fakes.gateways == {}


def test_failed_gateway_is_reported_and_still_deleted(capsys):
    fakes = Fakes(gateway_end="FAILED")
    code, out = run(fakes, capsys)
    assert code == 1
    assert "FAIL  gateway (MCP, AWS_IAM)" in out
    assert fakes.gateways == {} and fakes.roles == set()


def test_what_cannot_be_deleted_is_listed(capsys):
    fakes = Fakes(fail_delete_gateway=True)
    code, out = run(fakes, capsys)
    assert code == 1
    assert "LEFT IN THE ACCOUNT" in out and "AgentCore gateway rl-probe-abc123-x1y2z3" in out
    assert fakes.roles == set() and fakes.engines == {}


def test_quota_stop_counts_only_on_demand_quotas():
    assert probe.quota_stop([q for q in NOVA_QUOTAS if "Nova Lite" in q["QuotaName"]]) is None
    zero_tokens = {"QuotaName": "On-demand model inference tokens per minute for Amazon Nova Lite", "Value": 0}
    assert probe.quota_stop([zero_tokens]) == f"quota {zero_tokens['QuotaName']!r} is 0"
    for not_used in (
        "Model units per provisioned model for the 300k context length variant for Amazon Nova Lite",
        "Cross-region model inference requests per minute for Amazon Nova Lite",
        "Global cross-region model inference tokens per minute for Amazon Nova Lite",
        "Sum of in-progress and submitted batch inference jobs using a base model for Nova Lite V1",
    ):
        assert probe.quota_stop([{"QuotaName": not_used, "Value": 0}]) is None, not_used
    assert probe.quota_stop([]) is None


def test_trust_policy_is_limited_to_this_account_and_the_probe_gateways():
    statement = probe.trust_policy(ACCOUNT, "rl-probe-abc123")["Statement"][0]
    assert statement["Principal"] == {"Service": "bedrock-agentcore.amazonaws.com"}
    assert statement["Condition"]["StringEquals"] == {"aws:SourceAccount": ACCOUNT}
    assert statement["Condition"]["ArnLike"]["aws:SourceArn"].endswith(f":{ACCOUNT}:gateway/rl-probe-abc123-*")


def test_poll_gives_up_after_the_timeout():
    with pytest.raises(TimeoutError):
        probe.poll(lambda: "CREATING", lambda s: s == "READY", sleep=lambda s: None, timeout=20, step=5)


def test_describe_error_without_a_response():
    assert probe.describe_error(ValueError("boom")) == "ValueError: boom"
