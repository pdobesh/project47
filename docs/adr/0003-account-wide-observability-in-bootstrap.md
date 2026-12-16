# ADR 0003: Account-wide observability and the Session B roles live in bootstrap/

Date: 2026-12-16. Status: accepted.

## Context

Session B adds the live gateway and makes its decisions visible (PLAN.md, phases B1 to B7). Three
parts of that do not fit the rule that `rl-apply` builds everything in `infra/`:

1. **Transaction Search** (decision O2). The brief reads Cedar decisions from spans. Spans reach
   CloudWatch Logs only when X-Ray's trace segment destination is `CloudWatchLogs`, and X-Ray may
   write to the log group `aws/spans` only through a CloudWatch Logs resource policy. The destination
   and the indexing rule `Default` are settings of the whole account in the region, not resources of
   the lab. On 2026-12-16 the account had the destination `XRay`, the rule `Default` at 0 %, no
   CloudWatch Logs resource policy and no X-Ray resource policy.
2. **Delivery resource policies.** In B5, `rl-apply` creates log and trace deliveries for the
   gateways. CloudWatch Logs and X-Ray then need resource policies that let the log delivery
   service write. If none exists, the documentation has the caller create one, which needs
   `logs:PutResourcePolicy` or `xray:PutResourcePolicy`. Both are account-wide. With either one,
   `rl-apply` could open any log group or X-Ray to any principal.
3. **Actions without a resource type.** Some actions that the new roles need cannot be narrowed by
   ARN (Service Authorization Reference, read 2026-12-16):
   - `ssm:GetCommandInvocation` and `ssm:ListCommandInvocations` list no resource type. They are
     needed by `rl-tool-live`, which polls for the result of its own command.
   - `xray:PutTraceSegments` lists no resource type. It is needed by `rl-agent`.
   - `cloudwatch:PutMetricData` is tied to a namespace (condition key `cloudwatch:namespace`), not to
     an ARN. It is needed by `rl-agent`.

## Decision

- `bootstrap/observability.tf`, applied by the owner as the admin identity, holds:
  - Transaction Search: the CloudWatch Logs resource policy `rl-transaction-search` (principal
    `xray.amazonaws.com`, `logs:PutLogEvents` on `aws/spans` and `/aws/application-signals/data`,
    source `arn:aws:xray:<region>:<account>:*`, the account as source account),
    `aws_xray_trace_segment_destination = "CloudWatchLogs"`, and the indexing rule `Default` at 1 %,
    the share that is indexed free.
  - `rl-gateway-log-delivery`: a CloudWatch Logs resource policy. It lets
    `delivery.logs.amazonaws.com` create streams and put events, only in
    `/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/rl-tools-*`, only for this account's
    deliveries.
  - `rl-gateway-trace-delivery`: an X-Ray resource policy. It lets the log delivery service put
    trace segments only for resources `gateway/rl-tools-*` (`logs:LogGeneratingResourceArns`), only
    from delivery sources `rl-*`, only for this account.
- `rl-apply` keeps no `logs:PutResourcePolicy` and no `xray:PutResourcePolicy`.
- The roles `rl-tool-live`, `rl-gateway-live` and `rl-agent` are added in `bootstrap/` like every
  other role, each with a golden file.
- The four actions above run on `"*"` with `aws:RequestedRegion = eu-north-1`, and
  `cloudwatch:PutMetricData` also with `cloudwatch:namespace = bedrock-agentcore`.
  `bootstrap/tests/roles.tftest.hcl` lists them and allows `"*"` for nothing else.
- Each resource policy has a golden file in `bootstrap/tests/golden/resource-policies/`. The test
  `bootstrap/tests/observability.tftest.hcl` checks it and checks rules:
  - one service principal per statement;
  - this account as source;
  - the service's own ARNs as source ARN;
  - only the lab's log groups or gateways.

## Consequences

- Transaction Search is on for the whole account in `eu-north-1`, not only for the lab. Every X-Ray
  span in the region is ingested into CloudWatch Logs at CloudWatch prices, and 1 % is indexed. The
  lab sends a few hundred spans: cents (PLAN.md, section 10).
- **Destroying `bootstrap/` does not switch Transaction Search off.** Terraform cannot read a
  "previous" destination. To switch it off, the owner runs
  `aws xray update-trace-segment-destination --destination XRay` and removes the log group
  `aws/spans`.
- Whether B5's deliveries succeed without `logs:PutResourcePolicy` and `xray:PutResourcePolicy`,
  given these resource policies, is shown only by the first B5 apply. The documentation describes
  automatic creation when no suitable policy exists. It does not say whether the caller still needs
  the action when a policy exists. If the apply is denied, the rule of CLAUDE.md applies: a new
  permissions pull request with the one denied action, narrowed. It is not a reason to move the
  deliveries out of `infra/`.
- The trust policy of `rl-agent` allows AgentCore Runtime only for `runtime/rl_agent-*`, which is
  narrower than the documentation's example (`arn:aws:bedrock-agentcore:<region>:<account>:*`).
  Brief 7's first deploy proves it. If it fails, that is a permissions pull request.
- `rl-tool-live` can read the result of any SSM command in the region, not only its own: there is
  no way to narrow it. The command IDs are random, and the function asks only for the one it sent.
