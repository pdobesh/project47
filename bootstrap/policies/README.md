# Role policies

One file per role, `<role>.json.tftpl`, rendered by `roles.tf` with `templatefile`. JSON has no
comments, so the reasons live here. The rendered result for account `111122223333` is in
`../tests/golden/<role>.json`; `python tools/update_golden.py` rewrites those files after a change.

Placeholders, and nothing else: `${partition}`, `${region}`, `${account_id}`, `${model_id}`,
`${project_tag}`, `${state_bucket}`, `${state_prefix}`, `${evidence_bucket}`, `${agent_runtime}`,
`${agent_state}`, `${plans_prefix}`, `${artifacts_bucket}`. The last three are Brief 7's own keys
(`project47/…`); they do not follow `${state_prefix}`, which is `project47` since the state move.

## Shared parts and the one managed policy (Brief 7, A0)

`parts/<part>.json.tftpl` holds statements that several roles must carry unchanged. Each file is a
JSON object with `Statement` only.

| Part | Carried by | How |
|---|---|---|
| `agent-read` | `rl-plan`, `rl-ci-agent-plan` | appended to the role's own inline policy |
| `agent-stack` | `rl-apply`, `rl-ci-agent-deploy` | the customer managed policy `policy/rl/rl-agent-stack`, attached to both |
| `rl-operator-agent` | `rl-operator` | the role's whole inline policy (`rl-operator.json.tftpl` has no statement of its own); the role is new, the operator roles of Briefs 3 and 4 stay with the drills (PLAN.md, S2) |

`rl-agent-stack` is the one exception to "one inline policy per role, no managed policy". IAM counts
all inline policies of a role against one limit of 10,240 characters; `rl-apply` with the agent
statements inline came to 10,299. A managed policy has its own limit of 6,144 characters, and one
policy attached to both roles makes "the agent statements of `rl-apply` and `rl-ci-agent-deploy` are
identical" true by construction. Its golden file is `../tests/golden/managed/rl-agent-stack.json`, and
each role's golden file shows it under `managed_policies`. The CI roles deny every change to it.

## The CI roles (`/rl/ci/`, PLAN.md decision D1)

`rl-ci-agent-plan` and `rl-ci-agent-deploy` trust GitHub's OIDC provider (owned by `projekt41`) for
this repository only, with `StringEquals` on the immutable subject (numeric owner and repository IDs).
Each carries explicit denies, the only Deny statements in this module:

- everything but the named IAM reads (`NotAction`, no wildcard) on `role/rl/ci/*`,
  `policy/rl/rl-agent-stack`, the OIDC provider, and the Brief 6 state keys of `bootstrap/` and `infra/`;
- `s3:BypassGovernanceRetention` on the state and artifacts buckets.

Access Analyzer warns `SPECIFIC_GITHUB_REPO_AND_BRANCH_RECOMMENDED` on the pull request statement of
`rl-ci-agent-plan`: a pull request has no branch to pin, so the statement requires the workflow name
instead. `tools/check_golden.py` lists it as accepted.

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
| `gateway/${*}`, `policy-engine/${*}` (`rl-apply`, `TagResource` only) | the create-time placeholder ARN, nothing else | `CreateGateway` and `CreatePolicyEngine` with tags check `TagResource` on `gateway/*` or `policy-engine/*` before the resource has an ID (first `infra/` applies of A5 and B3). `${*}` is IAM's literal asterisk; a plain `*` would match every gateway or engine in the account. The statements require `Project = aws-reliability-lab` and allow only the lab's three tag keys. |
| `function:rl-*`, `role/rl/*`, `parameter/rl/agent/enabled`, `parameter/rl/agent/gateway-url`, `parameter/rl/agent/cases-gateway-url`, `document/rl-evidence` | lab resources by name | Names are fixed in `infra/`. The two URL parameters hold the two gateways' MCP endpoints; `infra-agent/` reads both and the runtime's `selfcheck` mode (A8) uses the cases one for rows 17 and 18. `rl-apply` manages them; the plan roles and `rl-ci-agent-deploy` only read them. |
| `rl-*-<account>-<region>` (S3) | `rl-evidence-…`, `rl-artifacts-…` | Bucket ARNs carry no account; the name does. |
| `delivery:*` | every log delivery in the region | Delivery IDs are random; sources and destinations are named `rl-*`. |
| `ec2:…:instance/*` with `ssm:resourceTag/RlLiveTarget` | the nodes that take part in live triage | `rl-tool-live` sends its command by tag; `SendCommand` authorizes the document and every target instance. The tag is not `Project`: the nodes of `project43` and `project44` keep their own value there, which their roles and tools rely on, and Brief 8 sends a document that writes to `Project = aws-reliability-lab`. The document statement has no tag condition, because a document carries no such tag. |
| `runtime/rl_agent-*`, `log-group:/aws/bedrock-agentcore/runtimes/rl_agent-*` | the Brief 7 agent runtime, its endpoints, its log groups | Runtime IDs are `<name>-<10 characters>`; names allow no hyphen (`[a-zA-Z][a-zA-Z0-9_]{0,47}`, CreateAgentRuntime API reference). The name is `var.agent_runtime_name`. IAM's `*` also matches `/`, so `runtime/rl_agent-*` covers the endpoint ARNs `runtime/<id>/runtime-endpoint/<name>` too: right for the roles that manage the runtime. |
| `runtime/rl_agent-??????????` | the runtime ARN only | The operator part (`rl-operator-agent`) may invoke the runtime and its endpoint `live`, never `DEFAULT`. `InvokeAgentRuntime` is checked on both ARNs, so the runtime ARN is written with ten `?`, which cannot match an endpoint ARN. |
| `runtime/${*}` (written `$${*}` in the template) | the create-time placeholder | As `gateway/${*}`: `CreateAgentRuntime` with tags checks `TagResource` before the runtime has an ID. It also creates the `DEFAULT` endpoint and checks `CreateAgentRuntimeEndpoint` on the same placeholder (first `infra-agent/` apply, 2026-12-18): that one action is allowed there, with no tag condition because it carries no tags. |
| `workload-identity/rl_agent-*` | the runtime's workload identity | Created and deleted with the runtime, like the gateways' `rl-tools-*`. Unlike a gateway, `CreateAgentRuntime` also tags it with the runtime's tags (second `infra-agent/` apply, 2026-12-21), so a separate statement allows `TagResource` there, with `Project = aws-reliability-lab` and only the lab's three tag keys. Like `CreateWorkloadIdentity`, IAM checks that `TagResource` on the directory `workload-identity-directory/default` as well (third apply, 2026-12-21), so the statement names both. |
| `rl-artifacts-<account>-<region>/agent/*` | the agent zip | Read by version ID, so `s3:GetObjectVersion` as well as `s3:GetObject`. |
| `alarm:rl_agent-*` | the runtime's alarms | SHOULD part of the plan; named after the runtime. |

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

ADR 0003 records these four. Brief 7 (A0) adds seven, all without a resource type in the service
authorization reference:

- `bedrock-agentcore:CreateAgentRuntime` (`rl-agent-stack`): tied to the tag `Project` like the
  gateway create.
- `bedrock-agentcore:ListAgentRuntimes`, `ListAgentRuntimeVersions`, `ListAgentRuntimeEndpoints`
  (`rl-agent-stack`, `agent-read`): list calls. The plan expected the last two on the runtime ARN; the
  reference lists no resource type for them.
- `xray:PutTelemetryRecords`, `xray:GetSamplingRules`, `xray:GetSamplingTargets` (`rl-agent`): the
  other three actions of the AgentCore Runtime execution role's tracing.

## Known gaps, to settle with the first apply (PLAN.md, section 12)

- Whether `CreateGateway` also creates a workload identity and so needs
  `bedrock-agentcore:CreateWorkloadIdentity`. The probe prints the field; add the action only if it
  is there.
- Log deliveries (Session B): CloudWatch Logs and X-Ray update a resource policy when a delivery is
  created. `rl-apply` gets no `logs:PutResourcePolicy` or `xray:PutResourcePolicy`. The second
  permissions pull request (B1) puts those resource policies into `bootstrap/observability.tf`
  instead. Whether a delivery then succeeds without those two actions is shown by the first B5 apply.
- `rl-agent` (Brief 7) has what the plan names (A0): its zip by version ID, its own log groups
  (`CreateLogGroup`, `DescribeLogStreams`, `DescribeLogGroups`, streams and events), the four X-Ray
  actions and the metrics namespace. No ECR, no workload access token (the agent signs its gateway
  calls with SigV4), no `logs:PutResourcePolicy` (PLAN.md O1). Its first deploy names what is
  missing, one action at a time.
- `CreateAgentRuntime` lists `iam:PassWorkloadIdentityTemplate` and
  `bedrock-agentcore:PassCapacityProvider` among its related actions in the service authorization
  reference. Neither is granted; the first deploy shows whether a plain runtime needs either.
- Lambda and S3 read actions follow what the AWS provider calls today. A denied action in an apply is
  added on its own, in a new pull request, never as a wildcard.
