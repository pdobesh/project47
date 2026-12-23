# Observations

What the running system showed, as against what the documentation says. Dates are when it was
seen. Account ids and the random suffixes of ids are masked.

## B5: seeing policy decisions (2026-12-17)

Set-up: both gateways deliver their application logs to a 7-day log group and their traces to X-Ray
(`infra/modules/tool-gateway/deliveries.tf`); Transaction Search is on (`bootstrap/`). The engine
`rl_tools` is attached to the cases gateway in `LOG_ONLY`.

Three calls as `rl-triage` on the cases gateway, one MCP connection, no live call:

| Call | Policy decision (application log) | What the caller got |
|---|---|---|
| `get_evidence`, `source: case:c001`, profile `node_disk` | ALLOW, determining policy `cases_get_evidence` | the evidence text and its ID |
| `get_evidence`, `source: live`, profile `node_disk` | DENY, "No policy applies to the request (denied by default)." | `bad_source` from the function |
| `get_evidence`, `source: case:c001`, profile `shell` | DENY, same reason | `bad_profile` from the function |

The two denied calls still reached the function: in `LOG_ONLY` the policy decides but changes
nothing. The saved record is `results/gateway/b5-policy-log-2026-12-17.json`.

### 1. The application log holds the decisions (the documentation says it does not)

The AWS gateway metrics page says "Gateway application logs don't include policy authorization
decisions." They do. Each `tools/call` has an event `Policy evaluation completed` (ALLOW) or
`Policy evaluation denied request` (DENY, `isError: true`) with these fields in `body.policy`:
`decision`, `reason` (a denial only), `determiningPolicies`, `policyEngineArn`, `principal`
(`entityType`, `entityId`), `latencyMs` and `temporal_evaluation_invoked`. The community report the
brief mentions is right, and for this setup it is the best place to read a single decision.

### 2. `principal.id` is the assumed-role ARN without the session name (decision C4)

`principal.entityId` is `arn:aws:sts::<account>:assumed-role/rl-triage`, although the caller signed
as `.../rl-triage/<session name>`. This is the form the Policy guide describes. The policies accept
this form and the one with a session name; only the first has been seen, and only for `rl-triage`.
`rl-agent` has not called a gateway yet (B7).

### 3. The trace spans do not hold the decision in `LOG_ONLY`

In `aws/spans` the invoke span (`AgentCore.Gateway.InvokeTool`) has
`aws.agentcore.policy.authorization_decision = LOG_ONLY_ASYNC` and
`aws.agentcore.gateway.policy.mode = LOG_ONLY`, not `ALLOW` or `DENY`. The documentation names only
`ALLOW` and `DENY`. The `AgentCore.Policy.PartiallyAuthorizeActions` span (from `tools/list`) has
`allowed_tools` and `denied_tools`. No span of the three calls names the caller. A span cannot be used
to read a decision, or the caller, in `LOG_ONLY`; whether `ENFORCE` changes that is not known yet.

### 4. The metrics count the decisions, with the mode as a dimension

Namespace `AWS/Bedrock-AgentCore`, metrics `AllowDecisions` and `DenyDecisions`. For the hour of the
three calls, with `OperationName=AuthorizeAction`, `Mode=LOG_ONLY`, the engine and the cases gateway:
Allow 1 (policy `cases_get_evidence`) and Deny 2, as the log says. The dimensions seen are `Mode`,
`OperationName` (`AuthorizeAction`, `PartiallyAuthorizeActions`), `PolicyEngine`, `Policy`,
`TargetResource` and `ToolName`. `ToolName` goes with `PartiallyAuthorizeActions`, not with
`AuthorizeAction`, so a deny of one tool cannot be split out of the metric. The `LogOnly*` metrics of the
documentation (`LogOnlyMatches`, `LogOnlyDecisionFlips`, `LogOnlyEvalIncomplete`) are not in the
namespace.

### 5. The application log keeps request and response bodies

`Started processing request` carries the request body (the tool arguments) and `Successfully
processed request` carries the response body (the tool result). This is why every tool result is
cut, redacted and hashed inside the function before it is returned (decisions S2 and S4): the gateway
log stores what the function returns, and anyone who can read the log group can read it. The log
group has 7-day retention and is readable by the read-only user.

### What this changes

- The live matrix in `LOG_ONLY` (B6) reads each decision from the application log
  (`Policy evaluation completed` or `denied request`), not from a span. The plan said span.
- Whether to drop the form with a session name from the policies is decided after `rl-agent` has been
  seen (B7); `rl-triage` alone is one observation.
- The application log is now a place where redacted evidence text is stored for 7 days; the
  retention stays at 7 days.
- From the apply of step 13 of Brief 7 on (decided on 2026-12-23, decision O2), the log delivery of the live gateway
  leaves out the field `body`, so no evidence of a real node reaches the log. AWS can leave out only the whole field (`logs
  describe-configuration-templates`), so the decision and the caller go with it. In `ENFORCE` the spans still hold the
  decision, but not the caller. The cases gateway keeps every field.

### Not seen yet

- A decision in `ENFORCE`, in the response and in the log.
- Which entry in `aws/spans` carries the decision once the mode is `ENFORCE`.

## B6: the live matrix in LOG_ONLY (2026-12-17)

`tools/policy_matrix.py --profile rl-triage`: 15 rows (1 to 14 and 23), cases gateway in `LOG_ONLY`, live
gateway in `ENFORCE`. 14 rows behaved as the offline matrix said; one did not. The report of that run is
`results/gateway/matrix-2026-12-17-log_only-first-run.json`; it holds the evidence ID of each answer and no
text.

- **Allowed rows (1 to 6, 11, 12):** ALLOW by `cases_get_evidence` (or `cases_get_runbook`), the caller is the
  role ARN without a session name every time. Rows 11 and 12 pass the policy and are stopped by the function
  (`bad_source`, `bad_pod`).
- **Denied rows (7, 9, 10, 23):** DENY, "No policy applies to the request (denied by default).", and the call
  still reached the function (`bad_source`, `bad_profile`): `LOG_ONLY` changes nothing.
- **IAM rows (13, 14):** the connection to the live gateway is refused with HTTP 403 before any policy runs;
  no decision is logged.
- **Row 8 (no `source`) differed.** The offline model expected the function's `bad_source`. The gateway never
  called the function: it answered a `ValidationException` ("Missing required field(s): 'source'") from the
  tool's input schema, in `LOG_ONLY` too. The engine logged a DENY for it with the reason "Authorization denied
  due to policy evaluation errors: Property source is missing but required", and no determining policy. So the
  gateway validates the schema before the function, and Cedar fails on a missing attribute instead of
  evaluating to "no policy applies". The tool now expects `denied` for a missing required field in either
  mode (`missing_required`); the matrix has one such row.
- The caller's session name in the report (`botocore-session-<number>`) is a time stamp, not a secret.
- **Second run, with the corrected tool: 15 of 15** (`results/gateway/matrix-2026-12-17-log_only.json`). Row 8
  now expects and gets `denied` with a DENY in the log; every other row is as in the first run.
- Rows 13 and 14 (IAM) and rows 7 to 12 and 23 are now seen live in `LOG_ONLY`. What the same rows give in
  `ENFORCE` (the policy denials stopping at the gateway) is the next run.

## B6: the live matrix in ENFORCE (2026-12-18)

After the owner's apply both gateways are in `ENFORCE`. The matrix as `rl-triage`, the same 15 rows as in
`LOG_ONLY`: **15 of 15 as expected** (`results/gateway/matrix-2026-12-18-enforce.json`).

- Rows 7 to 10 and 23 (a `source` or profile that no policy allows, and row 8 without `source`) are stopped at
  the gateway: JSON-RPC error `-32002`, "Tool Execution Denied: Tool call not allowed due to policy enforcement",
  with the engine's reason in brackets. The function is not called: a denied call's trace has no
  `AgentCore.Gateway.InvokeTool.cases___get_evidence` span, which every allowed call has. The application log
  has the same DENY and the caller as in `LOG_ONLY`.
- Rows 11 and 12 (Cedar allows `case:c../live/x` and a bad pod name) still reach the function, which refuses
  them (`bad_source`, `bad_pod`). The policy text is not narrower than in `LOG_ONLY`: the function's own check
  is still needed for them.
- **The spans hold the decision in `ENFORCE`.** Each denied call has a span `AgentCore.Policy.AuthorizeAction`
  with `aws.agentcore.policy.authorization_decision = DENY` and `authorization_reason`, and its parent
  `AgentCore.Gateway.InvokeTool` with status `ERROR`, `jsonrpc.error.code = -32002` and the decision `DENY`. The
  allowed calls have `ALLOW` and the determining policy. This answers the open point of B5 (section 3): in
  `LOG_ONLY` the span says `LOG_ONLY_ASYNC`, in `ENFORCE` it says `ALLOW` or `DENY`. No span names the caller;
  the caller is in the application log only. Saved: row 7 with its two spans,
  `results/gateway/policy-denial-2026-12-18-enforce.json`.
- Metrics for the hour of the run, `Mode=ENFORCE`, `OperationName=AuthorizeAction`, the cases gateway:
  `AllowDecisions` 8 (rows 1 to 6, 11, 12), `DenyDecisions` **4** for 5 denied calls. Most likely the
  missing one is row 8, whose DENY comes from a policy evaluation error (`source` missing); not checked.
- The IAM denial (rows 13 and 14, `rl-triage` on the live gateway) is refused before any policy runs, as in
  `LOG_ONLY`.

## B7: what rl-agent and rl-triage cannot do (2026-12-18)

`tools/identity_check.py` as `default` (`claude-ro`), against the deployed roles, with no write anywhere.

- Each role has exactly one inline policy, named after the role, and no attached policy, as its golden file says.
- Access Analyzer `CheckAccessNotGranted` gave PASS for every group on both roles: SSM (send command, start
  session, read or write a parameter, so neither role can switch the kill switch), Lambda (invoke, update code),
  the Terraform state bucket (read, write, delete, list), IAM (pass role, create role, change a role policy,
  create a key), Step Functions (start an execution) and EC2 (run, stop, terminate, change an instance).
- The control check, the model call each role is given, came back FAIL on both roles, as it must: the checker
  does find a granted action.
- `iam:SimulatePrincipalPolicy` with `aws:RequestedRegion = eu-north-1` gave the same 16 of 16 (`implicitDeny`
  for every action of the six groups, `allowed` for the model call).
- Both APIs answer `claude-ro` (`ReadOnlyAccess`), so the check needs no new permission.
- What it does not show: anything about resource policies that might name these roles (the gateway and Lambda
  resource policies are checked by their own golden files), and the SCP, which can only take permissions away.

## B7: the kill switch on the live tool function (2026-12-18)

Run by the owner with `tools/killswitch_probe.py`, which calls the function `rl-tool-live` directly (no lab
identity can reach the live gateway before Brief 7), with the owner's admin profile.

- `off`: the parameter `/rl/agent/enabled` became `false` (version 2). After waiting out the function's
  10-second cache (2 s were left), `get_runbook` and `get_evidence` both answered
  `{"error": "agent disabled", "retryable": false}`, status 200, no function error
  (`results/gateway/killswitch-2026-12-18-disabled.json`). `get_runbook` was called first: 3235 ms, a cold
  start; `get_evidence` took 301 ms. The function does not look at the tool name or the arguments before the
  switch, as the handler says.
- `on`: the parameter became `true` (version 3). `get_runbook` answered with an evidence ID, not truncated,
  1084 characters, 719 ms (`killswitch-2026-12-18-enabled.json`). `get_evidence` was not called: it would send a
  command to the lab node.
- A read afterwards as `claude-ro` showed the parameter `true`, version 3.
- What this does not show: the gateway, IAM or Cedar on the path, and how fast `off` reaches a run in progress.
  The probe waits for the cache to expire, so the up-to-10-second delay of decision K1 is not measured here; the
  Brief 7 test `tools/killswitch_test.py` measures it through the runtime.
