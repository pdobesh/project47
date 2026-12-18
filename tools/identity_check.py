"""Prove what rl-agent and rl-triage cannot do (decision P2, brief step 15), from their deployed policies.

    python tools/identity_check.py                 # as default (claude-ro); read-only
    python tools/identity_check.py --save          # also write results/gateway/identity-<date>.json

For each role the script reads the deployed inline and attached policies (the golden file allows one
inline policy named after the role and none attached; anything else is a failed check of its own) and
asks IAM Access Analyzer `CheckAccessNotGranted` whether a policy grants any action of each group
below: SSM, Lambda, the Terraform state bucket, IAM, Step Functions and EC2. A group without
resources is checked on every resource; the state bucket group names the bucket. One control check per
role asks about the model call the role does have and must come back FAIL, so a checker that passes
everything is caught.

If Access Analyzer refuses the call (the Free plan may), every check runs with
`iam:SimulatePrincipalPolicy` on the role instead, with `aws:RequestedRegion = eu-north-1` (without it
the Free plan SCP turns every answer into explicitDeny). The report names the method used.

Every call is a read: no role, policy or resource changes. Exit code 0 when every check is as
expected, 1 when one is not, 2 on an AWS error. The profile comes from --profile (default `default`),
never from the environment. Uses boto3: on Windows, JSON arguments to the aws command break in
PowerShell.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))  # run as a script: python tools/identity_check.py

from agent import mcp_client  # noqa: E402

REGION = "eu-north-1"
ROLES = ("rl-agent", "rl-triage")
CHECK = "CheckAccessNotGranted"
SIMULATE = "SimulatePrincipalPolicy"
MODEL_ARN = f"arn:aws:bedrock:{REGION}::foundation-model/amazon.nova-lite-v1:0"
STATE_BUCKET = "tfstate-{account}-" + REGION

# (name, actions, resource templates). Not granted on any resource unless resources are named.
NOT_GRANTED: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("ssm", ("ssm:SendCommand", "ssm:StartSession", "ssm:GetParameter", "ssm:PutParameter"), ()),
    ("lambda", ("lambda:InvokeFunction", "lambda:InvokeFunctionUrl", "lambda:UpdateFunctionCode"), ()),
    (
        "state-bucket",
        ("s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket"),
        (f"arn:aws:s3:::{STATE_BUCKET}", f"arn:aws:s3:::{STATE_BUCKET}/*"),
    ),
    (
        "iam",
        ("iam:PassRole", "iam:CreateRole", "iam:PutRolePolicy", "iam:AttachRolePolicy",
         "iam:UpdateAssumeRolePolicy", "iam:CreateAccessKey"),
        (),
    ),
    ("step-functions", ("states:StartExecution", "states:StartSyncExecution"), ()),
    ("ec2", ("ec2:RunInstances", "ec2:StopInstances", "ec2:TerminateInstances", "ec2:ModifyInstanceAttribute"), ()),
)
CONTROL = ("control-model", ("bedrock:InvokeModel",), (MODEL_ARN,))
REFUSED = {"AccessDeniedException", "AccessDenied", "UnsupportedOperationException", "OptInRequired",
           "SubscriptionRequiredException"}


class AwsError(Exception):
    """An AWS error response; anything else is a bug and is raised as it is."""


def aws_code(exc: BaseException) -> str | None:
    response = getattr(exc, "response", None)
    if isinstance(response, dict) and isinstance(response.get("Error"), dict):
        return response["Error"].get("Code", "error")
    return None


def call(function, **kwargs) -> Any:
    try:
        return function(**kwargs)
    except Exception as exc:  # noqa: BLE001 - only an AWS error is turned into AwsError
        code = aws_code(exc)
        if code is None:
            raise
        raise AwsError(code) from exc


def documents(iam, role: str) -> tuple[str, list[tuple[str, dict]], dict]:
    """The role ARN, its policy documents by name, and the shape check against the golden file."""
    arn = call(iam.get_role, RoleName=role)["Role"]["Arn"]
    inline = call(iam.list_role_policies, RoleName=role)["PolicyNames"]
    attached = call(iam.list_attached_role_policies, RoleName=role)["AttachedPolicies"]
    found = []
    for name in inline:
        document = call(iam.get_role_policy, RoleName=role, PolicyName=name)["PolicyDocument"]
        found.append((f"inline:{name}", as_dict(document)))
    for policy in attached:
        version = call(iam.get_policy, PolicyArn=policy["PolicyArn"])["Policy"]["DefaultVersionId"]
        document = call(iam.get_policy_version, PolicyArn=policy["PolicyArn"], VersionId=version)["PolicyVersion"]["Document"]
        found.append((f"attached:{policy['PolicyName']}", as_dict(document)))
    shape_ok = list(inline) == [role] and not attached
    shape = {
        "name": "policy-shape",
        "expected": f"one inline policy named {role}, none attached (golden file)",
        "result": "PASS" if shape_ok else "FAIL",
        "policies": [name for name, _ in found],
        "as_expected": shape_ok,
    }
    return arn, found, shape


def as_dict(document: Any) -> dict:
    """IAM returns a document as a dict (boto3 decodes it) or, from some paths, as URL-encoded JSON."""
    return document if isinstance(document, dict) else json.loads(unquote(document))


def resources_for(templates: tuple[str, ...], account: str) -> list[str]:
    return [template.format(account=account) for template in templates]


def check_documents(analyzer, found: list[tuple[str, dict]], actions, resources) -> tuple[str, list[str]]:
    """PASS when no document grants any of the actions; the messages of the documents that do."""
    access: dict[str, list[str]] = {"actions": list(actions)}
    if resources:
        access["resources"] = list(resources)
    granted = []
    for name, document in found:
        response = call(analyzer.check_access_not_granted, policyDocument=json.dumps(document),
                        access=[access], policyType="IDENTITY_POLICY")
        if response["result"] != "PASS":
            granted.append(f"{name}: {response.get('message', response['result'])}")
    return ("FAIL" if granted else "PASS"), granted


def simulate(iam, arn: str, actions, resources) -> tuple[str, list[str]]:
    """PASS when IAM evaluates none of the actions as allowed for the role in this region."""
    kwargs: dict[str, Any] = {
        "PolicySourceArn": arn,
        "ActionNames": list(actions),
        "ContextEntries": [{"ContextKeyName": "aws:RequestedRegion", "ContextKeyValues": [REGION],
                            "ContextKeyType": "string"}],
    }
    if resources:
        kwargs["ResourceArns"] = list(resources)
    results = call(iam.simulate_principal_policy, **kwargs)["EvaluationResults"]
    allowed = [f"{r['EvalActionName']} on {r.get('EvalResourceName', '*')}: {r['EvalDecision']}"
               for r in results if r["EvalDecision"] == "allowed"]
    return ("FAIL" if allowed else "PASS"), allowed


def run(session, method: str = "auto", log=print) -> dict:
    """Every check for every role; the report is not masked yet."""
    identity = call(session.client("sts", region_name=REGION).get_caller_identity)
    account, caller = identity["Account"], identity["Arn"]
    iam = session.client("iam", region_name=REGION)
    analyzer = session.client("accessanalyzer", region_name=REGION)
    used = SIMULATE if method == "simulate" else CHECK
    roles: dict[str, dict] = {}
    for role in ROLES:
        arn, found, shape = documents(iam, role)
        checks = [shape]
        for name, actions, templates in (*NOT_GRANTED, CONTROL):
            resources = resources_for(templates, account)
            expected = "FAIL" if name == CONTROL[0] else "PASS"
            if used == CHECK:
                try:
                    result, detail = check_documents(analyzer, found, actions, resources)
                except AwsError as exc:
                    if method != "auto" or str(exc) not in REFUSED:
                        raise
                    log(f"{CHECK} refused ({exc}); every check runs with {SIMULATE}")
                    return run(session, "simulate", log)
            else:
                result, detail = simulate(iam, arn, actions, resources)
            entry = {"name": name, "actions": list(actions), "resources": resources or ["*"],
                     "expected": expected, "result": result, "as_expected": result == expected}
            if detail:
                entry["detail"] = detail
            checks.append(entry)
            log(f"{role:10} {name:15} {result} (expected {expected})")
        log(f"{role:10} {'policy-shape':15} {shape['result']} ({', '.join(shape['policies']) or 'no policy'})")
        roles[role] = {"arn": arn, "checks": checks}
    total = sum(len(r["checks"]) for r in roles.values())
    passed = sum(c["as_expected"] for r in roles.values() for c in r["checks"])
    return {
        "date": dt.datetime.now(dt.timezone.utc).date().isoformat(),
        "method": used,
        "region": REGION,
        "caller": caller,
        "roles": roles,
        "summary": {"checks": total, "as_expected": passed},
    }


def mask_tree(value: Any) -> Any:
    if isinstance(value, str):
        return mcp_client.mask(value)
    if isinstance(value, list):
        return [mask_tree(item) for item in value]
    if isinstance(value, dict):
        return {key: mask_tree(item) for key, item in value.items()}
    return value


def save(document: dict, results: Path = mcp_client.RESULTS) -> Path:
    results.mkdir(parents=True, exist_ok=True)
    path = results / f"identity-{document['date']}.json"
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return path


def main(argv: list[str] | None = None, session_factory=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", default="default", help="AWS profile, read-only is enough (default: %(default)s)")
    parser.add_argument("--method", choices=["auto", "check", "simulate"], default="auto",
                        help=f"auto: {CHECK}, and {SIMULATE} if it is refused")
    parser.add_argument("--save", action="store_true", help="write the masked report to results/gateway/")
    args = parser.parse_args(argv)
    if session_factory is None:
        import boto3

        session_factory = boto3.Session
    try:
        report = mask_tree(run(session_factory(profile_name=args.profile, region_name=REGION), args.method))
    except AwsError as exc:
        print(f"AWS error: {exc}")
        return 2
    summary = report["summary"]
    print(f"method {report['method']}: {summary['as_expected']} of {summary['checks']} checks as expected")
    if args.save:
        print(f"saved {save(report).relative_to(REPO).as_posix()}")
    return 0 if summary["as_expected"] == summary["checks"] else 1


if __name__ == "__main__":
    sys.exit(main())
