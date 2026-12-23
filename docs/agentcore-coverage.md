# What this lab uses of Amazon Bedrock AgentCore

Written 2026-12-18 at the end of Brief 6, from the Terraform in `infra/` and `infra-agent/` and from what the
live checks showed. "Used" means created by Terraform in this repository and exercised in a record under
`results/` or `docs/observations.md`. The row of the runtime (Brief 7) is from 2026-12-22.

| Part of AgentCore | In this lab | Where | Evidence |
|---|---|---|---|
| **Gateway** | **Used.** Two gateways, `AWS_IAM` authorizer, protocol `MCP` (version `2025-11-25`), one Lambda target each, tools named `<target>___<tool>`. | `infra/gateways.tf`, `infra/modules/tool-gateway/` | `results/gateway/` (smoke test, matrix, IAM denial) |
| Gateway: authorizers other than IAM (`CUSTOM_JWT`, OAuth) | Not used. Every caller is an IAM role in one account (ADR 0005). | | |
| Gateway: interceptors, semantic tool search (`search_type`), debug detail in errors (`exception_level`) | Not used; all three are unset on purpose. | `infra/modules/tool-gateway/main.tf` | `terraform output`: `interceptors = 0` |
| Gateway: target types other than Lambda | Not used. | | |
| **Policy** (Cedar) | **Used.** One engine `rl_tools` attached to both gateways, four policies, `validation_mode = FAIL_ON_ANY_FINDINGS`; `LOG_ONLY` on the cases gateway until the matrix passed, then `ENFORCE`. | `infra/policy_engine.tf`, `gateway/policies/` | matrix in both modes; policy denial with its spans |
| Policy: anything beyond hand-written Cedar | Not used. The policies are Cedar templates written by hand and rendered the same way by Terraform and Python. | `gateway/policies/` | |
| **Observability** | **Used.** Application log and trace deliveries for both gateways (from step 13 of Brief 7 on, the log of the live one without message bodies); Transaction Search for the account (ADR 0003); the metrics `AllowDecisions` and `DenyDecisions`. | `infra/modules/tool-gateway/`, `bootstrap/observability.tf` | `docs/observations.md`, B5 and B6 |
| Observability: the `LogOnly*` metrics of the documentation | Not seen. They are absent from the namespace `AWS/Bedrock-AgentCore`. | | `docs/observations.md`, B5 |
| **Workload identity** | **Created, not used by us.** `CreateGateway` creates one per gateway with the caller's credentials, and `DeleteGateway` removes it. `rl-apply` has exactly the actions for that. | `bootstrap/` (the `rl-apply` policy) | permissions pull requests #12 and #13 of Brief 6 |
| **Runtime** | **Used (Brief 7).** The runtime `rl_agent` on platform version `V1`; the endpoint `live` is pinned to one version (ADR 0006). The information call, the self-check and one triage run answered; that run ended before the first model call. | `infra-agent/`, `infra/modules/agent-runtime` | `results/agent/`, `results/gateway/matrix-2026-12-22-rl-agent.json` |
| Memory | Not used. | | |
| Browser | Not used. | | |
| Code Interpreter | Not used. | | |
| Identity (token vault, OAuth credential providers) | Not used. | | |

## Limits of what was checked

- Everything was checked in `eu-north-1` on an AWS Free plan account, and the Free plan ends on 2027-05-09.
- Whether `ENFORCE` filters `tools/list` for a caller who may use only some tools was not tested; the policy
  span `PartiallyAuthorizeActions` exists and showed both tools allowed for `rl-triage`.
- The live tool's success path (`SendCommand` on a node) was not run, because there is no lab node.
- The kill switch was tested by calling the function directly, not through the gateway.
- AWS Greenlight, Dogwood and the IAM agent identity preview were not evaluated.
