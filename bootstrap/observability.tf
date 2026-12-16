# Transaction Search (PLAN.md, decision O2) and the resource policies that the log and trace
# deliveries of the gateways need (Phase B1, docs/adr/0003-account-wide-observability-in-bootstrap.md).
#
# Everything here is account-wide in the region, so the owner applies it as the admin identity, not
# rl-apply in infra/. rl-apply gets neither logs:PutResourcePolicy nor xray:PutResourcePolicy: the
# policies a delivery would otherwise write are written here, once, ahead of Phase B5.
#
# Destroying these resources does not switch Transaction Search off. The X-Ray destination stays
# CloudWatchLogs until someone sets it back to XRay (ADR 0003).
#
# Each policy comes from policies/resource-policies/<name>.json.tftpl with the placeholders of
# roles.tf; tests/observability.tftest.hcl compares it with
# tests/golden/resource-policies/<name>.json, rendered for account 111122223333.

locals {
  # Policy name -> the service that stores it.
  resource_policy_services = {
    "rl-transaction-search"     = "logs" # X-Ray writes spans into aws/spans
    "rl-gateway-log-delivery"   = "logs" # delivery of gateway application logs to their log groups
    "rl-gateway-trace-delivery" = "xray" # delivery of gateway traces to X-Ray
  }

  resource_policy_documents = {
    for name, service in local.resource_policy_services :
    name => jsondecode(templatefile("${path.module}/policies/resource-policies/${name}.json.tftpl", local.template_vars))
  }

  # The free share of indexed spans (CloudWatch pricing): keep the account at it.
  span_indexing_percentage = 1
}

resource "aws_cloudwatch_log_resource_policy" "this" {
  for_each = { for name, service in local.resource_policy_services : name => service if service == "logs" }

  policy_name     = each.key
  policy_document = jsonencode(local.resource_policy_documents[each.key])
}

resource "aws_xray_resource_policy" "this" {
  for_each = { for name, service in local.resource_policy_services : name => service if service == "xray" }

  policy_name     = each.key
  policy_document = jsonencode(local.resource_policy_documents[each.key])
}

# X-Ray writes spans to CloudWatch Logs (aws/spans) only after its resource policy allows it.
resource "aws_xray_trace_segment_destination" "this" {
  destination = "CloudWatchLogs"

  depends_on = [aws_cloudwatch_log_resource_policy.this]
}

resource "aws_xray_indexing_rule" "default" {
  name = "Default"

  rule {
    probabilistic {
      desired_sampling_percentage = local.span_indexing_percentage
    }
  }

  depends_on = [aws_xray_trace_segment_destination.this]
}
