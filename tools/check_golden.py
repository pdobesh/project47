"""Check the golden role files against IAM itself, before anything is applied.

Two read-only calls on the files in bootstrap/tests/golden/ (rendered for account 111122223333, so no
real resource is involved):
  1. IAM Access Analyzer ValidatePolicy on every trust and inline policy, and on the resource
     policies in golden/resource-policies/ (Phase B1): grammar, unknown actions, redundant
     statements. Policy validation is part of the Free plan.
  2. iam:SimulateCustomPolicy on the allow/deny pairs in CASES below: what each role must and must not
     be able to do.

    python tools/check_golden.py                     # profile "default" (read-only is enough)
    python tools/check_golden.py --profile other

Exit code 1 if any finding is an error or warning, or any pair is not as expected. Uses boto3: on
Windows, JSON arguments to the aws command break in PowerShell.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

GOLDEN = Path(__file__).resolve().parent.parent / "bootstrap" / "tests" / "golden"
A = "111122223333"
R = "eu-north-1"
GW = f"arn:aws:bedrock-agentcore:{R}:{A}:gateway"
EVIDENCE = f"arn:aws:s3:::rl-evidence-{A}-{R}"
STATE = f"arn:aws:s3:::tfstate-{A}-{R}"


def ctx(**kv: str) -> list[dict]:
    return [{"ContextKeyName": k, "ContextKeyValues": [v], "ContextKeyType": "string"} for k, v in kv.items()]


TAGGED = ctx(**{"aws:RequestTag/Project": "aws-reliability-lab", "aws:RequestedRegion": R})
OWN = ctx(**{"s3:ResourceAccount": A})  # the bucket belongs to this account
FOREIGN = ctx(**{"s3:ResourceAccount": "444455556666"})  # a bucket of the same name in another account
IN_REGION = ctx(**{"aws:RequestedRegion": R})
LAB_INSTANCE = ctx(**{"ssm:resourceTag/Project": "aws-reliability-lab"})
OTHER_INSTANCE = ctx(**{"ssm:resourceTag/Project": "something-else"})
INSTANCE = f"arn:aws:ec2:{R}:{A}:instance/i-0123456789abcdef0"

# (role, action, resource, context, expected decision)
CASES = [
    ("rl-triage", "bedrock:InvokeModel", f"arn:aws:bedrock:{R}::foundation-model/amazon.nova-lite-v1:0", [], "allowed"),
    ("rl-triage", "bedrock:InvokeModel", f"arn:aws:bedrock:{R}::foundation-model/amazon.nova-pro-v1:0", [], "implicitDeny"),
    ("rl-triage", "bedrock-agentcore:InvokeGateway", f"{GW}/rl-tools-cases-a1b2c3d4e5", [], "allowed"),
    ("rl-triage", "bedrock-agentcore:InvokeGateway", f"{GW}/rl-tools-live-a1b2c3d4e5", [], "implicitDeny"),
    ("rl-triage", "ssm:SendCommand", f"arn:aws:ssm:{R}:{A}:document/rl-evidence", [], "implicitDeny"),
    ("rl-triage", "lambda:InvokeFunction", f"arn:aws:lambda:{R}:{A}:function:rl-tool-cases", [], "implicitDeny"),
    ("rl-apply", "bedrock-agentcore:CreateGateway", "*", TAGGED, "allowed"),
    ("rl-apply", "bedrock-agentcore:CreateGateway", "*", ctx(**{"aws:RequestedRegion": R}), "implicitDeny"),
    ("rl-apply", "bedrock-agentcore:CreatePolicyEngine", "*", ctx(**{"aws:RequestTag/Project": "other", "aws:RequestedRegion": R}), "implicitDeny"),
    ("rl-apply", "bedrock-agentcore:DeleteGateway", f"{GW}/rl-tools-cases-a1b2c3", [], "allowed"),
    ("rl-apply", "bedrock-agentcore:DeleteGateway", f"{GW}/someone-elses-gw-a1b2c3", [], "implicitDeny"),
    ("rl-apply", "iam:PassRole", f"arn:aws:iam::{A}:role/rl/rl-tool-cases", ctx(**{"iam:PassedToService": "lambda.amazonaws.com"}), "allowed"),
    ("rl-apply", "iam:PassRole", f"arn:aws:iam::{A}:role/rl/rl-tool-cases", ctx(**{"iam:PassedToService": "ec2.amazonaws.com"}), "implicitDeny"),
    ("rl-apply", "iam:PassRole", f"arn:aws:iam::{A}:role/rl-apply", ctx(**{"iam:PassedToService": "lambda.amazonaws.com"}), "implicitDeny"),
    ("rl-apply", "iam:CreateRole", f"arn:aws:iam::{A}:role/rl/anything", [], "implicitDeny"),
    ("rl-apply", "iam:PutRolePolicy", f"arn:aws:iam::{A}:role/rl-apply", [], "implicitDeny"),
    ("rl-apply", "s3:PutObject", f"{EVIDENCE}/cases/c001/node_disk.txt", OWN, "allowed"),
    ("rl-apply", "s3:PutObject", f"{EVIDENCE}/cases/c001/node_disk.txt", FOREIGN, "implicitDeny"),
    ("rl-apply", "s3:PutObject", f"{EVIDENCE}/live/0123abcd.txt", OWN, "implicitDeny"),
    ("rl-apply", "s3:PutObject", f"{STATE}/project46/bootstrap/terraform.tfstate", OWN, "implicitDeny"),
    ("rl-apply", "s3:PutObject", f"{STATE}/project46/infra/terraform.tfstate", OWN, "allowed"),
    ("rl-apply", "s3:PutBucketPolicy", EVIDENCE, OWN, "allowed"),
    ("rl-apply", "s3:PutBucketPolicy", EVIDENCE, FOREIGN, "implicitDeny"),
    ("rl-apply", "s3:CreateBucket", EVIDENCE, [], "allowed"),
    ("rl-apply", "s3:CreateBucket", "arn:aws:s3:::someone-elses-bucket", [], "implicitDeny"),
    ("rl-apply", "ssm:SendCommand", f"arn:aws:ssm:{R}:{A}:document/rl-evidence", [], "implicitDeny"),
    ("rl-plan", "bedrock-agentcore:InvokeGateway", f"{GW}/rl-tools-cases-a1b2c3", [], "implicitDeny"),
    ("rl-plan", "s3:GetObject", f"{STATE}/project46/infra/terraform.tfstate", OWN, "allowed"),
    ("rl-plan", "s3:GetObject", f"{STATE}/project46/infra/terraform.tfstate", FOREIGN, "implicitDeny"),
    ("rl-plan", "s3:GetObject", f"{STATE}/other-project/terraform.tfstate", OWN, "implicitDeny"),
    ("rl-plan", "s3:GetObject", f"{EVIDENCE}/cases/c001/node_disk.txt", OWN, "implicitDeny"),
    ("rl-tool-cases", "s3:GetObject", f"{EVIDENCE}/cases/c001/node_disk.txt", OWN, "allowed"),
    ("rl-tool-cases", "s3:GetObject", f"{EVIDENCE}/cases/c001/node_disk.txt", FOREIGN, "implicitDeny"),
    ("rl-tool-cases", "s3:GetObject", f"{EVIDENCE}/live/0123abcd.txt", OWN, "implicitDeny"),
    ("rl-tool-cases", "s3:ListBucket", EVIDENCE, OWN, "implicitDeny"),
    ("rl-gateway-cases", "lambda:InvokeFunction", f"arn:aws:lambda:{R}:{A}:function:rl-tool-cases", [], "allowed"),
    ("rl-gateway-cases", "lambda:InvokeFunction", f"arn:aws:lambda:{R}:{A}:function:rl-tool-live", [], "implicitDeny"),
    ("rl-gateway-cases", "bedrock-agentcore:AuthorizeAction", f"{GW}/rl-tools-live-a1b2c3", [], "implicitDeny"),
    # Session B (B1)
    ("rl-tool-live", "ssm:GetParameter", f"arn:aws:ssm:{R}:{A}:parameter/rl/agent/enabled", [], "allowed"),
    ("rl-tool-live", "ssm:PutParameter", f"arn:aws:ssm:{R}:{A}:parameter/rl/agent/enabled", [], "implicitDeny"),
    ("rl-tool-live", "ssm:SendCommand", f"arn:aws:ssm:{R}:{A}:document/rl-evidence", [], "allowed"),
    ("rl-tool-live", "ssm:SendCommand", f"arn:aws:ssm:{R}::document/AWS-RunShellScript", [], "implicitDeny"),
    ("rl-tool-live", "ssm:SendCommand", INSTANCE, LAB_INSTANCE, "allowed"),
    ("rl-tool-live", "ssm:SendCommand", INSTANCE, OTHER_INSTANCE, "implicitDeny"),
    ("rl-tool-live", "ssm:SendCommand", INSTANCE, [], "implicitDeny"),
    ("rl-tool-live", "ssm:GetCommandInvocation", "*", IN_REGION, "allowed"),
    ("rl-tool-live", "ssm:GetCommandInvocation", "*", ctx(**{"aws:RequestedRegion": "us-east-1"}), "implicitDeny"),
    ("rl-tool-live", "s3:PutObject", f"{EVIDENCE}/live/0123abcd.txt", OWN, "allowed"),
    ("rl-tool-live", "s3:PutObject", f"{EVIDENCE}/live/0123abcd.txt", FOREIGN, "implicitDeny"),
    ("rl-tool-live", "s3:PutObject", f"{EVIDENCE}/cases/c001/node_disk.txt", OWN, "implicitDeny"),
    ("rl-tool-live", "s3:GetObject", f"{EVIDENCE}/cases/c001/node_disk.txt", OWN, "implicitDeny"),
    ("rl-gateway-live", "lambda:InvokeFunction", f"arn:aws:lambda:{R}:{A}:function:rl-tool-live", [], "allowed"),
    ("rl-gateway-live", "lambda:InvokeFunction", f"arn:aws:lambda:{R}:{A}:function:rl-tool-cases", [], "implicitDeny"),
    ("rl-gateway-live", "bedrock-agentcore:AuthorizeAction", f"{GW}/rl-tools-live-a1b2c3", [], "allowed"),
    ("rl-gateway-live", "bedrock-agentcore:AuthorizeAction", f"{GW}/rl-tools-cases-a1b2c3", [], "implicitDeny"),
    ("rl-agent", "bedrock-agentcore:InvokeGateway", f"{GW}/rl-tools-cases-a1b2c3d4e5", [], "allowed"),
    ("rl-agent", "bedrock-agentcore:InvokeGateway", f"{GW}/rl-tools-live-a1b2c3d4e5", [], "allowed"),
    ("rl-agent", "bedrock-agentcore:InvokeGateway", f"{GW}/someone-elses-gw-a1b2c3", [], "implicitDeny"),
    ("rl-agent", "bedrock:InvokeModel", f"arn:aws:bedrock:{R}::foundation-model/amazon.nova-pro-v1:0", [], "implicitDeny"),
    ("rl-agent", "cloudwatch:PutMetricData", "*", ctx(**{"aws:RequestedRegion": R, "cloudwatch:namespace": "bedrock-agentcore"}), "allowed"),
    ("rl-agent", "cloudwatch:PutMetricData", "*", ctx(**{"aws:RequestedRegion": R, "cloudwatch:namespace": "AWS/Lambda"}), "implicitDeny"),
    ("rl-agent", "ssm:SendCommand", f"arn:aws:ssm:{R}:{A}:document/rl-evidence", [], "implicitDeny"),
    ("rl-agent", "lambda:InvokeFunction", f"arn:aws:lambda:{R}:{A}:function:rl-tool-live", [], "implicitDeny"),
]


def inline_policy(document: dict) -> dict:
    (policy,) = document["inline_policies"].values()
    return policy


def validate(analyzer, documents: dict[str, dict]) -> int:
    problems = 0
    for role, document in sorted(documents.items()):
        checks = [("trust", document["trust_policy"], "RESOURCE_POLICY", "AWS::IAM::AssumeRolePolicyDocument"),
                  ("inline", inline_policy(document), "IDENTITY_POLICY", None)]
        for label, policy, policy_type, resource_type in checks:
            kwargs = {"policyDocument": json.dumps(policy), "policyType": policy_type}
            if resource_type:
                kwargs["validatePolicyResourceType"] = resource_type
            findings = [f for page in analyzer.get_paginator("validate_policy").paginate(**kwargs) for f in page["findings"]]
            print(f"validate  {role:18} {label:7} findings={len(findings)}")
            for finding in findings:
                print(f"          {finding['findingType']} {finding['issueCode']}: {finding['findingDetails'][:200]}")
                problems += finding["findingType"] in ("ERROR", "SECURITY_WARNING", "WARNING")
    return problems


def validate_resource_policies(analyzer, policies: dict[str, dict]) -> int:
    problems = 0
    for name, document in sorted(policies.items()):
        kwargs = {"policyDocument": json.dumps(document["policy"]), "policyType": "RESOURCE_POLICY"}
        findings = [f for page in analyzer.get_paginator("validate_policy").paginate(**kwargs) for f in page["findings"]]
        print(f"validate  {name:26} {document['service']:5} findings={len(findings)}")
        for finding in findings:
            print(f"          {finding['findingType']} {finding['issueCode']}: {finding['findingDetails'][:200]}")
            problems += finding["findingType"] in ("ERROR", "SECURITY_WARNING", "WARNING")
    return problems


def simulate(iam, documents: dict[str, dict]) -> int:
    failures = 0
    for role, action, resource, context, expected in CASES:
        result = iam.simulate_custom_policy(
            PolicyInputList=[json.dumps(inline_policy(documents[role]))],
            ActionNames=[action], ResourceArns=[resource], ContextEntries=context,
        )
        got = result["EvaluationResults"][0]["EvalDecision"]
        failures += got != expected
        print(f"simulate  {'PASS' if got == expected else 'FAIL'}  {role:17} {action:38} {got:13} {resource.rsplit(':', 1)[-1]}")
    print(f"simulate  {len(CASES) - failures} of {len(CASES)} as expected")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", default="default")
    args = parser.parse_args()

    import boto3  # imported here so that --help works without boto3

    session = boto3.Session(profile_name=args.profile, region_name=R)
    documents = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(GOLDEN.glob("*.json"))}
    policies = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted((GOLDEN / "resource-policies").glob("*.json"))}
    analyzer = session.client("accessanalyzer")
    problems = validate(analyzer, documents) + validate_resource_policies(analyzer, policies)
    failures = simulate(session.client("iam"), documents)
    return 1 if problems or failures else 0


if __name__ == "__main__":
    sys.exit(main())
