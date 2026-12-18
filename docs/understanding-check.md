# Understanding check: Brief 6, tool gateway with policy

Answers written on 2026-12-18, from the golden role files, the gateway and policy settings and the live records
(`docs/observations.md`, `results/gateway/`). Where the lab did not show something, the answer says so.

## 1. What decides, IAM or Cedar, and why two gateways?

IAM decides **who may reach a gateway** (`bedrock-agentcore:InvokeGateway` on a gateway ARN) and what each
service role may touch. Cedar decides, for a caller who got in, **which tool with which input**. IAM cannot tell
tools or inputs apart inside one gateway, so the split between recorded cases and the live node is made by two
gateways, each with its own Lambda role, gateway role and mode. A third layer, the tool function, checks the
shapes Cedar cannot test (it has no regular expressions) and redacts.

The matrix has a column `layer` that says which one decides a row. Examples from the live run: row 13
(`rl-triage` on the live gateway) is refused by IAM with HTTP 403 before any policy runs; row 7 (`source: live` on
the cases gateway) is denied by Cedar with "No policy applies to the request (denied by default)"; row 11
(`case:c../live/x`) is allowed by Cedar and refused by the function (`bad_source`).

## 2. One call, hop by hop

1. `claude-ro` (the read-only user, profile `default`) calls `sts:AssumeRole` on `rl-triage`.
2. `rl-triage` sends the MCP request to `rl-tools-cases` with SigV4. IAM checks `InvokeGateway` on that
   gateway's ARN.
3. The gateway, as `rl-gateway-cases`, calls `AuthorizeAction` (and `PartiallyAuthorizeActions` for `tools/list`)
   on the policy engine `rl_tools`, with the caller `arn:aws:sts::<account>:assumed-role/rl-triage` (no session
   name; seen in the application log).
4. If Cedar allows (in `ENFORCE`; in `LOG_ONLY` the call goes on whatever the decision is), the gateway, as
   `rl-gateway-cases`, calls `lambda:InvokeFunction` on `rl-tool-cases`.
5. The function, as `rl-tool-cases`, checks the input, reads `cases/*` in the evidence bucket (`s3:GetObject`),
   redacts, cuts and hashes the text, and returns `{text, evidence_id, truncated}`.

On the live path step 5 is `rl-tool-live`: it reads the kill switch (`ssm:GetParameter` on
`/rl/agent/enabled`), sends the document `rl-evidence` with `ssm:SendCommand` to the instances tagged
`Project = aws-reliability-lab`, polls with `ssm:GetCommandInvocation`, and stores the text as `live/<sha256>.txt`
(`s3:PutObject`) before returning it. The caller there is `rl-agent`, assumed by the Runtime of Brief 7. **The
live path was not run end to end:** there is no lab node, and `rl-agent` has no runtime yet.

## 3. Why can the evaluation identity never reach the node?

Two independent reasons, neither of them Cedar:

- `rl-triage` has `InvokeGateway` on `rl-tools-cases-*` only. The live gateway refuses it with HTTP 403 (matrix
  rows 13 and 14, live).
- `ssm:SendCommand` is in exactly one role, `rl-tool-live` (the golden files and the identity proof: `rl-triage`
  and `rl-agent` hold no SSM action), and only the live gateway may invoke that function. On the cases path no
  role has any SSM permission, whatever the policies say.

Cedar is a third line on the live gateway: a policy permits only `rl-agent` with `source == "live"`.

## 4. Why SigV4 and not OAuth?

Every caller is an IAM role in one account. SigV4 with `AWS_IAM` gives the identity and the gateway permission
with no token service and no client secret to store or rotate. A company with an identity provider would use the
`CUSTOM_JWT` authorizer with its OIDC discovery URL, and the Cedar policies would match `AgentCore::OAuthUser`
with claims and scopes instead of `AgentCore::IamEntity` with a role ARN. This lab did not build that.

## 5. What can Cedar not see?

The text a tool returns, and the meaning of free text: no regular expressions, no look at the evidence, no look at
the model's proposal. `like "case:c*"` also matches `case:c../live/x` (matrix row 11, live), so the function checks
`source` with `^case:c[0-9]{3}$`, the `pod` pattern, the profile set, and redacts; the SSM document repeats the
`pod` pattern at the node; the proposal schema and the policy table in `rl_common` cover the proposal.

Two more things the live run showed that neither IAM nor Cedar covers by itself:

- The gateway validates the tool's input schema **before** the policy engine, so a call without `source` is
  refused by the gateway even in `LOG_ONLY` (row 8).
- The `DenyDecisions` metric counted four for five denied calls: the metric is not a complete record. The
  application log and the spans are.

## What this check does not claim

The matrix shows that the policy does what its rows say. It does not show that the rows are complete.
