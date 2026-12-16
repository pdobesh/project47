"""Phase A1 probe: does this account allow what Brief 6 needs? Owner-only.

The owner runs it, never Claude and never CI (.claude/settings.json denies it to Claude):

    python tools/probe_ai.py --profile <admin profile>

It needs an identity that can create and delete an IAM role, an AgentCore gateway and a policy
engine. Everything happens in eu-north-1. In order:

  1. sts:GetCallerIdentity. From here on the account ID is replaced by <ACCOUNT_ID> in everything
     printed, so the output can be pasted into the chat or the plan as it is.
  2. Service Quotas: every Bedrock quota whose name mentions the model ("Nova Lite").
  3. One Converse call to the model, at most 16 output tokens.
     STOP after 2 or 3 if an on-demand quota of the model is zero or the call is throttled: only AWS
     Support can change that, and nothing has been created yet. Provisioned, batch, cross-region and
     global quotas are printed but do not count: Brief 6 does not use them.
  4. Access Analyzer CheckAccessNotGranted on a small built-in policy: one check must PASS, one FAIL.
  5. A throw-away IAM role /rl/rl-probe-<hex>, trusted by bedrock-agentcore.amazonaws.com for this
     account and gateways named rl-probe-<hex>-* only. It has no permissions.
  6. A gateway rl-probe-<hex> (MCP, AWS_IAM authorizer, tagged like the lab). Waits for READY and
     prints the whole GetGateway answer: the ID and whether it is "<name>-<suffix>", the URL, the MCP
     versions, and whether the service created a workload identity.
  7. One more CreateGateway with an MCP version that cannot exist, so that the error names the
     versions the service accepts. This call is expected to fail.
  8. A policy engine rl_probe_<hex> (tagged). Waits for ACTIVE and prints the whole answer.
  9. Deletes the gateways, the engine and the role, also after an error or Ctrl+C, and waits until
     they are gone. Anything it cannot delete is printed by name: delete it in the console.

Exit code 0: every step worked. 1: a step failed; its full error is printed. 3: STOP (step 2 or 3).
130: interrupted (the clean-up still ran).

Cost: one Converse call of a few tokens and two Access Analyzer checks, a fraction of a cent. A
gateway and a policy engine without traffic cost nothing.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
from collections.abc import Callable

REGION = "eu-north-1"
DEFAULT_MODEL = "amazon.nova-lite-v1:0"
DEFAULT_QUOTA_NAME = "Nova Lite"
SERVICE = "bedrock-agentcore.amazonaws.com"
TAGS = {"Project": "aws-reliability-lab", "Repo": "project46", "ManagedBy": "probe"}
IMPOSSIBLE_MCP_VERSION = "1999-01-01"
WAIT_SECONDS = 300.0
ROLE_PROPAGATION_SECONDS = 10.0

# A policy shaped like rl-triage's gateway statement. The checks read only the document, so the
# example account is enough.
EXAMPLE_GATEWAYS = f"arn:aws:bedrock-agentcore:{REGION}:111122223333:gateway"
CHECK_POLICY = {
    "Version": "2012-10-17",
    "Statement": [
        {"Effect": "Allow", "Action": "bedrock-agentcore:InvokeGateway", "Resource": f"{EXAMPLE_GATEWAYS}/rl-tools-cases-*"}
    ],
}
ACCESS_CHECKS = [
    ("the live gateway is not granted", f"{EXAMPLE_GATEWAYS}/rl-tools-live-a1b2c3d4e5", "PASS"),
    ("the cases gateway is granted", f"{EXAMPLE_GATEWAYS}/rl-tools-cases-a1b2c3d4e5", "FAIL"),
]


class Stop(Exception):
    """A finding only AWS Support can change. Raised before anything is created."""


class Out:
    """Prints, with the account ID masked once it is known."""

    def __init__(self) -> None:
        self.account: str | None = None

    def mask(self, text: str) -> str:
        return text.replace(self.account, "<ACCOUNT_ID>") if self.account else text

    def __call__(self, *parts: object) -> None:
        print(self.mask(" ".join(str(p) for p in parts)), flush=True)


def error_code(exc: BaseException) -> str | None:
    response = getattr(exc, "response", None)
    return response.get("Error", {}).get("Code") if isinstance(response, dict) else None


def describe_error(exc: BaseException) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error", {})
        meta = response.get("ResponseMetadata", {})
        return (f"{error.get('Code')}: {error.get('Message')} "
                f"(HTTP {meta.get('HTTPStatusCode')}, request {meta.get('RequestId')})")
    return f"{type(exc).__name__}: {exc}"


def as_json(response: dict) -> str:
    return json.dumps({k: v for k, v in response.items() if k != "ResponseMetadata"}, indent=2, default=str)


def poll(fetch: Callable[[], str], done: Callable[[str], bool], sleep: Callable[[float], None],
         timeout: float = WAIT_SECONDS, step: float = 5.0) -> str:
    """Calls fetch until done(result); returns that result. TimeoutError after about `timeout` seconds."""
    waited = 0.0
    while True:
        result = fetch()
        if done(result):
            return result
        if waited >= timeout:
            raise TimeoutError(f"still {result} after {timeout:.0f} s")
        sleep(step)
        waited += step


def status_or_gone(call: Callable[[], dict]) -> Callable[[], str]:
    """A fetch for poll(): the resource's status, or "GONE" once the service no longer knows it."""

    def fetch() -> str:
        try:
            return call()["status"]
        except Exception as exc:
            if error_code(exc) == "ResourceNotFoundException":
                return "GONE"
            raise

    return fetch


def quota_stop(quotas: list[dict]) -> str | None:
    """A reason to stop if an on-demand quota of the model is zero.

    Brief 6 calls the model on demand in this region only. Provisioned throughput ("model units per
    provisioned model"), batch inference, cross-region and global quotas are not used, and a value of
    0 there is the normal state of an account.
    """
    for quota in quotas:
        name = quota.get("QuotaName", "")
        if not name.lower().startswith("on-demand"):
            continue
        if quota.get("Value") == 0:
            return f"quota {name!r} is 0"
    return None


def trust_policy(account: str, gateway_prefix: str) -> dict:
    return {
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Allow",
            "Principal": {"Service": SERVICE},
            "Action": "sts:AssumeRole",
            "Condition": {
                "StringEquals": {"aws:SourceAccount": account},
                "ArnLike": {"aws:SourceArn": f"arn:aws:bedrock-agentcore:{REGION}:{account}:gateway/{gateway_prefix}-*"},
            },
        }],
    }


class Cleanup:
    """Everything the probe created. run() deletes gateways, then engines, then roles, whatever failed."""

    def __init__(self, out: Out, agentcore, iam, sleep: Callable[[float], None]) -> None:
        self.out, self.agentcore, self.iam, self.sleep = out, agentcore, iam, sleep
        self.gateways: list[str] = []
        self.engines: list[str] = []
        self.roles: list[str] = []

    def _delete(self, kind: str, ident: str, get: Callable[[], dict], delete: Callable[[], object]) -> bool:
        try:
            status = poll(status_or_gone(get), lambda s: s not in ("CREATING", "UPDATING"), self.sleep)
            if status not in ("GONE", "DELETING"):
                delete()
            poll(status_or_gone(get), lambda s: s == "GONE", self.sleep)
            self.out(f"deleted   {kind} {ident}")
            return True
        except Exception as exc:
            self.out(f"ERROR     deleting {kind} {ident}: {describe_error(exc)}")
            return False

    def run(self) -> list[str]:
        """Deletes everything; returns what is left in the account."""
        left = []
        for gid in self.gateways:
            if not self._delete("gateway", gid,
                                lambda: self.agentcore.get_gateway(gatewayIdentifier=gid),
                                lambda: self.agentcore.delete_gateway(gatewayIdentifier=gid)):
                left.append(f"AgentCore gateway {gid}")
        for eid in self.engines:
            if not self._delete("policy engine", eid,
                                lambda: self.agentcore.get_policy_engine(policyEngineId=eid),
                                lambda: self.agentcore.delete_policy_engine(policyEngineId=eid)):
                left.append(f"AgentCore policy engine {eid}")
        for name in self.roles:
            try:
                self.iam.delete_role(RoleName=name)
                self.out(f"deleted   role {name}")
            except Exception as exc:
                if error_code(exc) == "NoSuchEntity":
                    continue
                self.out(f"ERROR     deleting role {name}: {describe_error(exc)}")
                left.append(f"IAM role {name}")
        return left


def run(client: Callable[[str], object], args: argparse.Namespace, out: Out,
        sleep: Callable[[float], None] = time.sleep, suffix: str | None = None) -> int:
    results: list[tuple[str, str]] = []

    def step(label: str, action: Callable[[], object]) -> object:
        out(f"--- {label}")
        try:
            value = action()
        except Stop:
            raise
        except Exception as exc:
            out(f"ERROR     {describe_error(exc)}")
            results.append((label, "FAIL"))
            return None
        results.append((label, "OK"))
        return value

    identity = step("identity", lambda: client("sts").get_caller_identity())
    if identity is None:
        return 1
    account = identity["Account"]
    out.account = account
    out(f"identity  {identity['Arn']} in {REGION}")

    def quotas() -> None:
        found = []
        for page in client("service-quotas").get_paginator("list_service_quotas").paginate(ServiceCode="bedrock"):
            found += [q for q in page["Quotas"] if args.quota_name.lower() in q["QuotaName"].lower()]
        for quota in found:
            out(f"quota     {quota['QuotaName']}: {quota['Value']} (adjustable: {quota.get('Adjustable')})")
        if not found:
            out(f"quota     no Bedrock quota name contains {args.quota_name!r}; the Converse call decides")
        reason = quota_stop(found)
        if reason:
            raise Stop(reason)

    def converse() -> None:
        try:
            response = client("bedrock-runtime").converse(
                modelId=args.model,
                messages=[{"role": "user", "content": [{"text": "Answer with the single word: ready"}]}],
                inferenceConfig={"maxTokens": 16, "temperature": 0},
            )
        except Exception as exc:
            if error_code(exc) in ("ThrottlingException", "ServiceQuotaExceededException"):
                raise Stop(f"the first Converse call was refused: {describe_error(exc)}") from exc
            raise
        text = "".join(part.get("text", "") for part in response["output"]["message"]["content"])
        out(f"converse  {args.model}: {text.strip()!r}, stop {response['stopReason']}, "
            f"usage {json.dumps(response['usage'])}, {response.get('metrics', {}).get('latencyMs')} ms")

    def access_checks() -> None:
        unexpected = []
        for label, resource, expected in ACCESS_CHECKS:
            response = client("accessanalyzer").check_access_not_granted(
                policyDocument=json.dumps(CHECK_POLICY),
                access=[{"actions": ["bedrock-agentcore:InvokeGateway"], "resources": [resource]}],
                policyType="IDENTITY_POLICY",
            )
            out(f"access    {label}: {response['result']} (expected {expected}). {response.get('message', '')}")
            if response["result"] != expected:
                unexpected.append(label)
        if unexpected:
            raise RuntimeError(f"unexpected results: {', '.join(unexpected)}")

    step("Bedrock quotas", quotas)
    step("one Converse call", converse)
    step("Access Analyzer CheckAccessNotGranted", access_checks)

    suffix = suffix or secrets.token_hex(3)
    name = f"rl-probe-{suffix}"
    engine_name = f"rl_probe_{suffix}"
    agentcore = client("bedrock-agentcore-control")
    iam = client("iam")
    cleanup = Cleanup(out, agentcore, iam, sleep)
    left: list[str] = []
    try:
        def role() -> str:
            response = iam.create_role(
                RoleName=name, Path="/rl/",
                AssumeRolePolicyDocument=json.dumps(trust_policy(account, name)),
                Description="Throw-away role of the Brief 6 probe. Safe to delete.",
                MaxSessionDuration=3600,
                Tags=[{"Key": k, "Value": v} for k, v in TAGS.items()],
            )
            cleanup.roles.append(name)
            out(f"role      {response['Role']['Arn']}")
            return response["Role"]["Arn"]

        role_arn = step("throw-away gateway role", role)

        def create_gateway(**extra) -> dict:
            return agentcore.create_gateway(
                roleArn=role_arn, protocolType="MCP", authorizerType="AWS_IAM",
                description="Throw-away gateway of the Brief 6 probe. Safe to delete.", tags=TAGS, **extra)

        def gateway() -> None:
            sleep(ROLE_PROPAGATION_SECONDS)
            for attempt in range(6):
                try:
                    created = create_gateway(name=name)
                    break
                except Exception as exc:
                    if attempt < 5 and error_code(exc) in ("ValidationException", "AccessDeniedException") \
                            and "role" in describe_error(exc).lower():
                        out(f"retry     {describe_error(exc)}")
                        sleep(ROLE_PROPAGATION_SECONDS)
                        continue
                    raise
            gid = created["gatewayId"]
            cleanup.gateways.append(gid)
            status = poll(lambda: agentcore.get_gateway(gatewayIdentifier=gid)["status"],
                          lambda s: s not in ("CREATING", "UPDATING"), sleep)
            answer = agentcore.get_gateway(gatewayIdentifier=gid)
            out(as_json(answer))
            out(f"gateway   ID {gid}: {'is' if gid.startswith(name + '-') else 'is NOT'} '<name>-<suffix>'")
            out(f"gateway   workload identity: {answer.get('workloadIdentityDetails') or 'none'}")
            out(f"gateway   MCP: {json.dumps(answer.get('protocolConfiguration'))}")
            if status != "READY":
                raise RuntimeError(f"gateway ended {status}: {answer.get('statusReasons')}")

        def impossible_version() -> None:
            try:
                created = create_gateway(name=f"{name}-v", protocolConfiguration={"mcp": {"supportedVersions": [IMPOSSIBLE_MCP_VERSION]}})
            except Exception as exc:
                if error_code(exc) == "ValidationException":
                    out(f"expected  {describe_error(exc)}")
                    return
                raise
            cleanup.gateways.append(created["gatewayId"])
            raise RuntimeError(f"the service accepted MCP version {IMPOSSIBLE_MCP_VERSION}")

        def policy_engine() -> None:
            created = agentcore.create_policy_engine(
                name=engine_name, description="Throw-away policy engine of the Brief 6 probe. Safe to delete.", tags=TAGS)
            eid = created["policyEngineId"]
            cleanup.engines.append(eid)
            status = poll(lambda: agentcore.get_policy_engine(policyEngineId=eid)["status"],
                          lambda s: s not in ("CREATING", "UPDATING"), sleep)
            answer = agentcore.get_policy_engine(policyEngineId=eid)
            out(as_json(answer))
            out(f"engine    ID {eid}: {'is' if eid.startswith(engine_name + '-') else 'is NOT'} '<name>-<suffix>'")
            if status != "ACTIVE":
                raise RuntimeError(f"policy engine ended {status}: {answer.get('statusReasons')}")

        if role_arn:
            step("gateway (MCP, AWS_IAM)", gateway)
            step("MCP versions the service accepts (expected error)", impossible_version)
        step("policy engine", policy_engine)
    finally:
        out("--- clean-up")
        left = cleanup.run()

    out("=== summary")
    for label, state in results:
        out(f"{state:5} {label}")
    if left:
        out("LEFT IN THE ACCOUNT, delete these in the console:")
        for item in left:
            out(f"  {item}")
    return 0 if all(state == "OK" for _, state in results) and not left else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--profile", required=True, help="AWS profile allowed to create IAM roles and AgentCore resources")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--quota-name", default=DEFAULT_QUOTA_NAME, help="text to look for in Bedrock quota names")
    args = parser.parse_args(argv)

    import boto3
    from botocore.config import Config

    session = boto3.session.Session(profile_name=args.profile, region_name=REGION)
    config = Config(region_name=REGION, retries={"mode": "standard", "max_attempts": 3})
    clients: dict[str, object] = {}

    def client(service: str):
        if service not in clients:
            clients[service] = session.client(service, config=config)
        return clients[service]

    out = Out()
    try:
        return run(client, args, out)
    except Stop as stop:
        out(f"STOP      {stop}. Nothing was created. Only AWS Support can change this: do not go on with Brief 6.")
        return 3
    except KeyboardInterrupt:
        out("interrupted; the clean-up above ran")
        return 130


if __name__ == "__main__":
    sys.exit(main())
