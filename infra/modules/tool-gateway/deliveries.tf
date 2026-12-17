# What the gateway sends out (PLAN.md decision O1, Phase B5): application logs to a log group, traces to
# X-Ray. Both are CloudWatch "vended" deliveries: a delivery source (the gateway), a delivery
# destination and a delivery that pairs them.
#
# Policy decisions are not in the application log (AWS says so on its gateway metrics page); they are
# in the spans of the traces (attribute aws.agentcore.policy.authorization_decision) and in the metrics
# AllowDecisions and DenyDecisions, which need no delivery. The traces need Transaction Search, which
# bootstrap/ switches on.
#
# The resource policies that let the delivery service write are in bootstrap/ (observability.tf), so
# rl-apply needs no PutResourcePolicy. They match these names:
#   log group         /aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/rl-tools-*
#   delivery sources  rl-*
# The gateway's name is rl-tools-<kind>, so every name below starts with it.
#
# Each delivery waits for both of its ends, and the trace delivery also waits for the log delivery, so
# the two never change CloudWatch Logs at the same moment. That is a precaution; AWS does not say it
# is needed.

locals {
  deliveries = var.deliveries ? toset(["logs", "traces"]) : toset([])
  log_group  = "/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/${var.name}"
}

resource "aws_cloudwatch_log_group" "gateway" {
  count = var.deliveries ? 1 : 0

  name              = local.log_group
  retention_in_days = var.log_retention_days
  tags              = var.tags
}

resource "aws_cloudwatch_log_delivery_source" "this" {
  for_each = local.deliveries

  name         = "${var.name}-${each.key}"
  log_type     = each.key == "logs" ? "APPLICATION_LOGS" : "TRACES"
  resource_arn = aws_bedrockagentcore_gateway.this.gateway_arn
  tags         = var.tags
}

resource "aws_cloudwatch_log_delivery_destination" "logs" {
  count = var.deliveries ? 1 : 0

  name                      = "${var.name}-logs"
  delivery_destination_type = "CWL"

  delivery_destination_configuration {
    destination_resource_arn = aws_cloudwatch_log_group.gateway[0].arn
  }

  tags = var.tags
}

resource "aws_cloudwatch_log_delivery_destination" "traces" {
  count = var.deliveries ? 1 : 0

  name                      = "${var.name}-traces"
  delivery_destination_type = "XRAY"
  tags                      = var.tags
}

resource "aws_cloudwatch_log_delivery" "logs" {
  count = var.deliveries ? 1 : 0

  delivery_source_name     = aws_cloudwatch_log_delivery_source.this["logs"].name
  delivery_destination_arn = aws_cloudwatch_log_delivery_destination.logs[0].arn
  tags                     = var.tags
}

resource "aws_cloudwatch_log_delivery" "traces" {
  count = var.deliveries ? 1 : 0

  delivery_source_name     = aws_cloudwatch_log_delivery_source.this["traces"].name
  delivery_destination_arn = aws_cloudwatch_log_delivery_destination.traces[0].arn
  tags                     = var.tags

  depends_on = [aws_cloudwatch_log_delivery.logs]
}
