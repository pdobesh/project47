# Role policies

One file per role, `<role>.json.tftpl`, rendered by `roles.tf` with `templatefile`. JSON has no
comments, so the reasons live here. The rendered result for account `111122223333` is in
`../tests/golden/<role>.json`; `python tools/update_golden.py` rewrites those files after a change.

Placeholders, and nothing else: `${partition}`, `${region}`, `${account_id}`, `${model_id}`,
`${project_tag}`, `${state_bucket}`, `${state_prefix}`, `${evidence_bucket}`, `${agent_runtime}`.

`resource-policies/<name>.json.tftpl` holds the account-wide resource policies of
`../observability.tf` (Transaction Search and the delivery policies, ADR 0003), with the same
placeholders. Their golden files are `../tests/golden/resource-policies/<name>.json`, written by the
same script.

## Resource patterns

| Pattern | Matches | Why a pattern |
|---|---|---|
| `gateway/rl-tools-cases-*`, `gateway/rl-tools-live-*` | one gateway each | Gateway IDs are `<name>-<random suffix>`, known only after creation. The AgentCore documentation uses the same form in the gateway role's trust policy. |
| `gateway/rl-tools-*` | both gateways | `rl-apply` manages both. |
| `policy-engine/rl_tools*` | the engine and every policy in it | Policy ARNs are `policy-engine/<id>/policy/<id>`, and the wildcard also covers `/`, so one pattern covers both (Access Analyzer flags a second ARN as redundant). |
| `function:rl-*`, `role/rl/*`, `parameter/rl/agent/enabled`, `document/rl-evidence` | lab resources by name | Names are fixed in `infra/`. |
| `rl-*-<account>-<region>` (S3) | `rl-evidence-…`, `rl-artifacts-…` | Bucket ARNs carry no account; the name does. |
| `delivery:*` | every log delivery in the region | Delivery IDs are random; sources and destinations are named `rl-*`. |
| `ec2:…:instance/*` with `ssm:resourceTag/Project` | the lab's tagged instances | `rl-tool-live` sends its command by tag; `SendCommand` authorizes the document and every target instance. The document statement has no tag condition, because a document carries no such tag. |
| `runtime/rl_agent-*`, `log-group:/aws/bedrock-agentcore/runtimes/rl_agent-*` | the Brief 7 agent runtime | Runtime IDs are `<name>-<10 characters>`; names allow no hyphen (`[a-zA-Z][a-zA-Z0-9_]{0,47}`, CreateAgentRuntime API reference). The name is `var.agent_runtime_name`. |

## S3 statements carry `s3:ResourceAccount`

An S3 bucket ARN names no account, and bucket names are global. If a lab bucket were deleted and someone
else created one with the same name, a name-only policy would let `rl-tool-cases` read planted
evidence and let the tools write into a stranger's bucket. Every S3 statement therefore requires
`s3:ResourceAccount` = `${account_id}`; `tests/roles.tftest.hcl` checks it. `s3:CreateBucket` is the
one exception: the bucket it names does not exist yet, and a new bucket is always the caller's own.
Code that calls S3 passes `ExpectedBucketOwner` as well (boto3), so the check also holds for any
identity whose policy is wider than these.

## Statements on `"Resource": "*"`

`tests/roles.tftest.hcl` allows `"*"` for these actions only, and each such statement must carry
`aws:RequestedRegion`:

- `bedrock-agentcore:CreateGateway`, `bedrock-agentcore:CreatePolicyEngine`: the service
  authorization reference lists no resource type for them, so no ARN can narrow them. The statement
  requires the tag `Project = aws-reliability-lab` on the request instead (`aws:RequestTag/Project`).
  Everything after creation (get, update, delete, targets, policies) is limited to the lab patterns.
- `bedrock-agentcore:ListGateways`, `bedrock-agentcore:ListPolicyEngines`, `ssm:DescribeParameters`:
  list calls without a resource type.
- `ssm:GetCommandInvocation`, `ssm:ListCommandInvocations` (`rl-tool-live`): no resource type. The
  function asks only for the command it sent; command IDs are random.
- `xray:PutTraceSegments` (`rl-agent`): no resource type.
- `cloudwatch:PutMetricData` (`rl-agent`): no ARN; the statement also requires
  `cloudwatch:namespace = bedrock-agentcore`.

ADR 0003 records these four.

## Known gaps, to settle with the first apply (PLAN.md, section 12)

- Whether `CreateGateway` also creates a workload identity and so needs
  `bedrock-agentcore:CreateWorkloadIdentity`. The probe prints the field; add the action only if it
  is there.
- Log deliveries (Session B): CloudWatch Logs and X-Ray update a resource policy when a delivery is
  created. `rl-apply` gets no `logs:PutResourcePolicy` or `xray:PutResourcePolicy`. The second
  permissions pull request (B1) puts those resource policies into `bootstrap/observability.tf`
  instead. Whether a delivery then succeeds without those two actions is shown by the first B5 apply.
- `rl-agent` (Brief 7) has only what the plan names: no ECR, no workload access token, no
  `logs:CreateLogGroup`. Its first deploy names what is missing, one action at a time.
- Lambda and S3 read actions follow what the AWS provider calls today. A denied action in an apply is
  added on its own, in a new pull request, never as a wildcard.
