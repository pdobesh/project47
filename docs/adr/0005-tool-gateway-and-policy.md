# ADR 0005: The evidence tools sit behind two gateways; IAM, Cedar and the function each decide a part

Date: 2026-12-18. Status: accepted.

## Context

The triage agent reads evidence with two read-only tools, `get_evidence` and `get_runbook`. Until Brief 6 they
were Python functions inside the agent process. Brief 6 moves them behind Amazon Bedrock AgentCore Gateways
and serves them as MCP tools, so that the rules about who may call what with which input are enforced outside
the model and outside the agent's code. Two kinds of data use the same two tools:

- recorded evidence of 15 synthetic cases (ADR 0002), which the evaluation identity `rl-triage` may read;
- live evidence from a lab node, which only the agent's own role `rl-agent` may read (Brief 7).

The work was built in `project46` and finished in `project47`, which took over the infrastructure and its
Terraform state on 2026-12-17 (PLAN.md, "Handover to project47"). Everything below was observed in this
account in `eu-north-1` between 2026-12-15 and 2026-12-18.

## Decision

1. **Two gateways, one per kind of data.** `rl-tools-cases` and `rl-tools-live`, both `AWS_IAM`, protocol
   `MCP`, one Lambda target each, each with its own Lambda role and gateway role. IAM cannot tell tools or
   inputs apart inside one gateway, so the split between recorded and live evidence is made by the gateway:
   `rl-triage` has `InvokeGateway` on the cases gateway only.
2. **One policy engine `rl_tools`, a mode per gateway, four Cedar policies.** `cases_get_evidence`,
   `cases_get_runbook`, `live_get_evidence`, `live_get_runbook`. Every policy is a conditional permit: the
   caller is one of the allowed roles, `context.input has source`, the `source` test, and for evidence the
   profile is one of five. There is no unconditional permit; anything else is denied by default.
3. **The function checks what Cedar cannot.** Cedar has no regular expressions, so `like "case:c*"` also
   matches `case:c../live/x`. The tool function checks `source` (`^case:c[0-9]{3}$` or exactly `live`), the
   profile and the `pod` pattern, redacts, cuts and hashes the result, and answers an expected failure as
   `{"error", "retryable"}`.
4. **Modes.** The live gateway was created in `ENFORCE` with the engine attached before any policy existed, so
   it denied everything until its policies were created. The cases gateway ran in `LOG_ONLY` until the live
   decision matrix passed (15 of 15 rows as `rl-triage`, 2026-12-17), then moved to `ENFORCE` by a pull request
   that changed one default (`cases_policy_mode`, pull request #19) and the owner's apply. `LOG_ONLY` stays valid
   as the way back.
5. **A kill switch in the live tool.** The parameter `/rl/agent/enabled` is read on every call (cache of at most
   10 seconds; any read error means disabled). The answer is `{"error": "agent disabled", "retryable": false}`.
   The owner writes it (`tools/kill_switch.py`, as `rl-apply`); the identity proof shows that `rl-agent` and
   `rl-triage` cannot.
6. **Decisions are read from the application log and from spans.** Both gateways deliver `APPLICATION_LOGS` and
   `TRACES`; account-wide Transaction Search is in ADR 0003. Decided on
   2026-12-23, in force from the apply of step 13 of Brief 7: the application log of the live gateway leaves out the
   message bodies, because they hold evidence text. The decision and its caller are in the same field, so for that
   gateway the decision is then read from the spans only.
7. **Every IAM role is in `bootstrap/`** with one inline policy and a golden file (ADR 0003 for the roles of
   Session B). The identity proof reads the deployed policies and asks Access Analyzer.

## What the live checks showed

These are the facts the decision stands on; the records are in `docs/observations.md` and `results/gateway/`.

- **The decision matrix** (`gateway/tests/decision_matrix.yaml`, 23 rows, a `layer` column that says who decides)
  passes offline in CI against the golden Cedar renders and, live as `rl-triage`, 15 of 15 rows in `LOG_ONLY`
  and 15 of 15 in `ENFORCE`. The rows of `rl-agent` (17 to 22), of `claude-ro` (15) and of `rl-apply` (16) were not
  run live: `rl-agent` has no runtime before Brief 7.
- **IAM refuses before any policy runs.** `rl-triage` on the live gateway gets HTTP 403, in both modes.
- **In `ENFORCE` a denied call stops at the gateway** with `-32002 Tool Execution Denied`; the function is not
  called (its span is missing from the trace). In `LOG_ONLY` the same call reached the function.
- **The gateway checks the tool's input schema before the policy engine.** A call without `source` is refused
  with a validation error; the engine still logs a DENY (a policy evaluation error). The expected result of
  that row is the same in both modes.
- **`principal.id` is the role ARN without a session name** for `rl-triage` (seen in the application log). The
  Cedar templates accept both forms; `rl-agent` has not been seen yet.
- **The application log holds the policy decision with the caller**, although the documentation says it does
  not. In `LOG_ONLY` the invoke span says `LOG_ONLY_ASYNC`; in `ENFORCE` the policy span says `ALLOW` or `DENY`
  with the reason. No span names the caller.
- **The deny metric undercounts.** For five denied calls `DenyDecisions` counted four; the missing one is
  probably the call that failed policy evaluation (not checked).
- **Identity proof.** `tools/identity_check.py` as `claude-ro`: `rl-agent` and `rl-triage` are granted none of
  SSM, Lambda, the Terraform state bucket, IAM, Step Functions or EC2, 16 of 16 checks as expected, with
  `CheckAccessNotGranted` (the Free plan accepts it) and with `SimulatePrincipalPolicy` in the region.
- **Kill switch.** Switched off, both live tools answered `agent disabled`; switched on, the runbook tool
  answered normally. This was done by calling the function directly, because no lab identity can reach the live
  gateway before Brief 7. The gateway, IAM and Cedar were not on that path, and the delay between `off` and the
  first refusal was not measured.

## Consequences

- Three layers decide, each of a different kind of thing: IAM (who may reach a gateway and what each service role
  may touch), Cedar (which tool, with which input, for which caller) and the function (the shapes Cedar cannot
  test, and redaction). A matrix row names the layer that decides it.
- The evaluation identity cannot reach the node: it has no `InvokeGateway` on the live gateway, and the only role
  with `ssm:SendCommand` is `rl-tool-live`, which only the live gateway can invoke. On the cases path no role
  has any SSM permission.
- The matrix shows that the policy does what its rows say. It does not show that the rows are complete.
- The live tool's success path (`SendCommand` on a node) has **not been run live**: there is no lab node
  (stand-in X3). It is tested with a stubbed SSM client only.
- `tools/list` is evaluated too: the span `AgentCore.Policy.PartiallyAuthorizeActions` holds `allowed_tools` and
  `denied_tools`. The only caller seen is `rl-triage` on the cases gateway, which gets both tools; a caller who
  gets only some of them has not been tested.
- Gateway targets and policies take no tags. That is the one exception to the tagging rule of this repository;
  everything else that has tags carries `Project`, `Repo` and `ManagedBy`.
- The role names `rl-*` are the same in `project46` and `project47`, so the last apply decides what IAM holds.
  Only `project47` applies now.
- Not adopted, not evaluated: AWS Greenlight, Dogwood and the IAM agent identity preview. The brief names them
  as out of scope; nothing here depends on them.

## Alternatives not taken

- **One gateway with Cedar alone separating recorded and live data.** One mistake in a policy would open the
  node to the evaluation identity. With two gateways IAM already forbids it.
- **An OAuth authorizer (`CUSTOM_JWT`).** Every caller is an IAM role in one account, so SigV4 gives identity and
  gateway permission with no token service and no client secret. A company with an identity provider would use
  the JWT authorizer, and Cedar would match `AgentCore::OAuthUser` with claims and scopes.
- **Checking `source` in Cedar alone.** `like` is a prefix pattern; the function and the S3 prefix in IAM close
  what it leaves open.
