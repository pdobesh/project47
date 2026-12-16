# The tool gateways (PLAN.md, Phase A5 and Session B). Phase A5: the cases gateway, IAM only (no
# policy engine yet, decision C5). Session B adds the live gateway as a second instance.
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
  tags              = local.tags
}
