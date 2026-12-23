# Log group, three metric filters and one alarm (decision O3). The group exists before the first
# invocation, with a short retention. bootstrap/ lets rl-apply manage exactly this group and the alarm
# name below; the role may write metrics only to the namespace bedrock-agentcore, and metric filters
# need no PutMetricData.

locals {
  # The one JSON line per run that agent/telemetry.py writes (Session B): tokens_total, tool_errors, escalated.
  # `= true` compares with the text "true" and matches no JSON boolean; `IS TRUE` does (logs test-metric-filter).
  metrics = {
    tokens_total = { pattern = "{ $.tokens_total = * }", value = "$.tokens_total", unit = "Count" }
    tool_errors  = { pattern = "{ $.tool_errors = * }", value = "$.tool_errors", unit = "Count" }
    escalated    = { pattern = "{ $.escalated IS TRUE }", value = "1", unit = "Count" }
  }
  metric_namespace = "RL/Agent"
}

resource "aws_cloudwatch_log_group" "runtime" {
  name              = "/aws/bedrock-agentcore/runtimes/${aws_bedrockagentcore_agent_runtime.this.agent_runtime_id}-live"
  retention_in_days = var.log_retention_days
  tags              = var.tags
}

# CreateAgentRuntime also makes the DEFAULT endpoint, and the service creates its log group at once, with
# no retention (first apply, 2026-12-21). Nothing invokes DEFAULT (rl-operator-agent may not), but such
# a group would keep whatever lands in it forever and outlive a destroy. Terraform takes it over through
# the import block in infra-agent/main.tf and gives it the retention and tags of the live group. It cannot
# be created first: its name holds the runtime ID.
resource "aws_cloudwatch_log_group" "default_endpoint" {
  name              = "/aws/bedrock-agentcore/runtimes/${aws_bedrockagentcore_agent_runtime.this.agent_runtime_id}-DEFAULT"
  retention_in_days = var.log_retention_days
  tags              = var.tags
}

resource "aws_cloudwatch_log_metric_filter" "this" {
  for_each = local.metrics

  name           = "${var.name}-${each.key}"
  log_group_name = aws_cloudwatch_log_group.runtime.name
  pattern        = each.value.pattern

  # No dimensions: a case or alert name as a dimension would turn into a cost and a leak.
  metric_transformation {
    name      = each.key
    namespace = local.metric_namespace
    value     = each.value.value
    unit      = each.value.unit
  }
}

resource "aws_cloudwatch_metric_alarm" "tokens" {
  alarm_name          = "${var.name}-tokens-5m"
  alarm_description   = "Tokens of the live agent in five minutes above ${var.token_alarm_threshold} (decision O3)."
  namespace           = local.metric_namespace
  metric_name         = "tokens_total"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = var.token_alarm_threshold
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  tags                = var.tags

  depends_on = [aws_cloudwatch_log_metric_filter.this]
}
