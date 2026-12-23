# The tool gateways (PLAN.md, Phase A5 and Session B), two instances of module tool-gateway.
#   cases  Phase A5, IAM only. Phase B3 attaches the policy engine in var.cases_policy_mode
#          (LOG_ONLY until the live matrix passed, ENFORCE since B6; decision C5).
#   live   Phase B3. Created in ENFORCE with the engine attached: it denies every call until its
#          own policies exist (policy_engine.tf), so it fails closed during its own creation.
# Phase B5 turns on both gateways' log and trace deliveries (var.gateway_deliveries).
#
# The roles come from bootstrap/ (decision I1). rl-apply cannot read IAM, so their ARNs are built here
# from the account; tests/tool_gateway.tftest.hcl checks them against bootstrap/'s golden files.

locals {
  tools           = jsondecode(file("${path.module}/../gateway/tools.schema.json")).tools
  role_arn_prefix = "arn:${local.partition}:iam::${local.account_id}:role/rl"
}

module "cases_gateway" {
  source = "./modules/tool-gateway"

  name              = "rl-tools-cases"
  target_name       = "cases"
  gateway_role_arn  = "${local.role_arn_prefix}/rl-gateway-cases"
  function_name     = "rl-tool-cases"
  function_role_arn = "${local.role_arn_prefix}/rl-tool-cases"
  package           = var.cases_package
  handler           = "gateway.functions.cases.handler.lambda_handler"
  environment       = { EVIDENCE_BUCKET = aws_s3_bucket.this["rl-evidence"].bucket }
  tools             = local.tools
  mcp_version       = var.mcp_version
  policy_engine     = { arn = aws_bedrockagentcore_policy_engine.tools.policy_engine_arn, mode = var.cases_policy_mode }
  deliveries        = var.gateway_deliveries
  log_bodies        = true # recorded cases, public in this repository; tools/policy_matrix.py reads the decisions
  tags              = local.tags
}

module "live_gateway" {
  source = "./modules/tool-gateway"

  name              = "rl-tools-live"
  target_name       = "live"
  gateway_role_arn  = "${local.role_arn_prefix}/rl-gateway-live"
  function_name     = "rl-tool-live"
  function_role_arn = "${local.role_arn_prefix}/rl-tool-live"
  package           = var.live_package
  handler           = "gateway.functions.live.handler.lambda_handler"
  environment       = { EVIDENCE_BUCKET = aws_s3_bucket.this["rl-evidence"].bucket }
  tools             = local.tools
  mcp_version       = var.mcp_version
  policy_engine     = { arn = aws_bedrockagentcore_policy_engine.tools.policy_engine_arn, mode = "ENFORCE" }
  deliveries        = var.gateway_deliveries
  log_bodies        = false # the evidence of a real node stays out of the log (decision O2)
  tags              = local.tags
}

# The live gateway's MCP endpoint for Brief 7 (PLAN.md decision D7): infra-agent/ reads it with
# data "aws_ssm_parameter" and passes it to the Runtime. The URL is not a secret. rl-apply may manage
# exactly this name (bootstrap/policies/rl-apply.json.tftpl, AgentParameters); rl-plan and
# rl-ci-agent-plan may read it.
resource "aws_ssm_parameter" "gateway_url" {
  name           = "/rl/agent/gateway-url"
  description    = "MCP endpoint of the live gateway rl-tools-live (project47, decision D7)."
  type           = "String"
  tier           = "Standard"
  insecure_value = module.live_gateway.gateway_url # not a secret; shown in plans and tests
  tags           = local.tags
}

# The cases gateway's MCP endpoint, for one reader only: the `selfcheck` mode of the agent runtime
# (PLAN.md decision A8, rows 17 and 18 of the decision matrix call this gateway as rl-agent). The agent's
# triage run never uses it; runtime_app.py takes it from RL_CASES_GATEWAY_URL for selfcheck and for
# nothing else. Same permissions as the live URL.
resource "aws_ssm_parameter" "cases_gateway_url" {
  name           = "/rl/agent/cases-gateway-url"
  description    = "MCP endpoint of the cases gateway rl-tools-cases, for the selfcheck mode of the agent runtime (project47, decision A8)."
  type           = "String"
  tier           = "Standard"
  insecure_value = module.cases_gateway.gateway_url # not a secret; shown in plans and tests
  tags           = local.tags
}
