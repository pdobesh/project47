# The log and trace deliveries of both gateways (Phase B5), with a mocked provider: no AWS credentials,
# no network calls to AWS. CI runs it on every pull request that touches infra/.
#
# Two things are checked. What is delivered: a log group, three delivery parts per kind (source,
# destination, delivery), the log types and the destination types. And that the names fit what
# bootstrap/ allows: the resource policies the delivery service writes through and the grants of
# the apply role, compared with their golden files (rendered for account 111122223333). A name that
# no policy covers would only fail at the owner's apply.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "111122223333"
      arn        = "arn:aws:iam::111122223333:user/reader"
      user_id    = "reader"
    }
  }
}

override_resource {
  target          = module.cases_gateway.aws_bedrockagentcore_gateway.this
  override_during = plan
  values = {
    gateway_arn = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-cases-abcdefghij"
  }
}

override_resource {
  target          = module.live_gateway.aws_bedrockagentcore_gateway.this
  override_during = plan
  values = {
    gateway_arn = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-live-klmnopqrst"
  }
}

override_resource {
  target          = module.cases_gateway.aws_cloudwatch_log_group.gateway[0]
  override_during = plan
  values = {
    arn = "arn:aws:logs:eu-north-1:111122223333:log-group:/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/rl-tools-cases"
  }
}

override_resource {
  target          = module.live_gateway.aws_cloudwatch_log_group.gateway[0]
  override_during = plan
  values = {
    arn = "arn:aws:logs:eu-north-1:111122223333:log-group:/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/rl-tools-live"
  }
}

override_resource {
  target          = aws_bedrockagentcore_policy_engine.tools
  override_during = plan
  values = {
    policy_engine_arn = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_tools-abcdefghij"
    policy_engine_id  = "rl_tools-abcdefghij"
  }
}

variables {
  cases_package = "tests/fixtures/package.placeholder"
  live_package  = "tests/fixtures/package.placeholder"
}

run "each_gateway_delivers_application_logs_and_traces" {
  command = plan

  assert {
    condition = alltrue([
      for kind in ["cases", "live"] : (
        output.gateway_deliveries[kind].log_group.name == "/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/rl-tools-${kind}"
        && output.gateway_deliveries[kind].log_group.retention_in_days == 7
        && output.gateway_deliveries[kind].sources.logs.name == "rl-tools-${kind}-logs"
        && output.gateway_deliveries[kind].sources.logs.log_type == "APPLICATION_LOGS"
        && output.gateway_deliveries[kind].sources.traces.name == "rl-tools-${kind}-traces"
        && output.gateway_deliveries[kind].sources.traces.log_type == "TRACES"
        && output.gateway_deliveries[kind].destinations.logs.type == "CWL"
        && output.gateway_deliveries[kind].destinations.traces.type == "XRAY"
        && output.gateway_deliveries[kind].deliveries.logs.source == "rl-tools-${kind}-logs"
        && output.gateway_deliveries[kind].deliveries.traces.source == "rl-tools-${kind}-traces"
      )
    ])
    error_message = "Each gateway has a 7-day log group, an APPLICATION_LOGS source into it (CWL) and a TRACES source into X-Ray (XRAY), paired by one delivery each."
  }

  assert {
    condition = (
      output.gateway_deliveries.cases.sources.logs.resource_arn == "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-cases-abcdefghij"
      && output.gateway_deliveries.cases.sources.traces.resource_arn == "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-cases-abcdefghij"
      && output.gateway_deliveries.live.sources.logs.resource_arn == "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-live-klmnopqrst"
      && output.gateway_deliveries.live.sources.traces.resource_arn == "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-live-klmnopqrst"
    )
    error_message = "Both sources of a gateway are that gateway, and no other."
  }

  assert {
    condition = alltrue([
      for kind in ["cases", "live"] :
      output.gateway_deliveries[kind].destinations.logs.arn == "arn:aws:logs:eu-north-1:111122223333:log-group:${output.gateway_deliveries[kind].log_group.name}"
    ])
    error_message = "The log destination is the gateway's own log group."
  }

  # The field "body" is the whole request and response of a tool call, so evidence text (decision O2).
  assert {
    condition = (
      try(contains(output.gateway_deliveries.live.deliveries.logs.record_fields, "body"), true) == false
      && length(setsubtract(["resource_arn", "event_timestamp", "request_id", "trace_id"], output.gateway_deliveries.live.deliveries.logs.record_fields)) == 0
    )
    error_message = "The application log of the live gateway must leave out the message bodies and keep the mandatory fields and the request and trace IDs."
  }

  assert {
    condition     = output.gateway_deliveries.cases.deliveries.logs.record_fields == null
    error_message = "The cases gateway keeps every field: tools/policy_matrix.py reads the policy decisions from the body."
  }

  assert {
    condition = alltrue(flatten([
      for kind in ["cases", "live"] : [
        output.gateway_deliveries[kind].log_group.tags == tomap({ Project = "aws-reliability-lab", Repo = "project47", ManagedBy = "terraform-infra" }),
        output.gateway_deliveries[kind].sources.logs.tags == tomap({ Project = "aws-reliability-lab", Repo = "project47", ManagedBy = "terraform-infra" }),
        output.gateway_deliveries[kind].sources.traces.tags == tomap({ Project = "aws-reliability-lab", Repo = "project47", ManagedBy = "terraform-infra" }),
        output.gateway_deliveries[kind].destinations.logs.tags == tomap({ Project = "aws-reliability-lab", Repo = "project47", ManagedBy = "terraform-infra" }),
        output.gateway_deliveries[kind].destinations.traces.tags == tomap({ Project = "aws-reliability-lab", Repo = "project47", ManagedBy = "terraform-infra" }),
        output.gateway_deliveries[kind].deliveries.logs.tags == tomap({ Project = "aws-reliability-lab", Repo = "project47", ManagedBy = "terraform-infra" }),
        output.gateway_deliveries[kind].deliveries.traces.tags == tomap({ Project = "aws-reliability-lab", Repo = "project47", ManagedBy = "terraform-infra" }),
      ]
    ]))
    error_message = "Every delivery resource and the log groups carry the three tags of the lab."
  }
}

run "names_are_covered_by_the_resource_policies_in_bootstrap" {
  command = plan

  # The log delivery policy names the log streams of /aws/vendedlogs/.../APPLICATION_LOGS/rl-tools-*.
  assert {
    condition = alltrue([
      for kind in ["cases", "live"] : startswith(
        "arn:aws:logs:eu-north-1:111122223333:log-group:${output.gateway_deliveries[kind].log_group.name}:log-stream:x",
        split("*", jsondecode(file("../bootstrap/tests/golden/resource-policies/rl-gateway-log-delivery.json")).policy.Statement[0].Resource)[0]
      )
    ])
    error_message = "A gateway log group is outside the log group pattern of the rl-gateway-log-delivery policy."
  }

  # The trace delivery policy accepts delivery sources named rl-*, and gateways named rl-tools-*.
  assert {
    condition = alltrue(flatten([
      for kind in ["cases", "live"] : [
        for source in ["logs", "traces"] : startswith(
          "arn:aws:logs:eu-north-1:111122223333:delivery-source:${output.gateway_deliveries[kind].sources[source].name}",
          split("*", jsondecode(file("../bootstrap/tests/golden/resource-policies/rl-gateway-trace-delivery.json")).policy.Statement[0].Condition.ArnLike["aws:SourceArn"])[0]
        )
      ]
    ]))
    error_message = "A delivery source name is outside the delivery-source pattern of the rl-gateway-trace-delivery policy."
  }

  assert {
    condition = alltrue(flatten([
      for kind in ["cases", "live"] : [
        for source in ["logs", "traces"] : startswith(
          output.gateway_deliveries[kind].sources[source].resource_arn,
          split("*", jsondecode(file("../bootstrap/tests/golden/resource-policies/rl-gateway-trace-delivery.json")).policy.Statement[0].Condition["ForAllValues:ArnLike"]["logs:LogGeneratingResourceArns"])[0]
        )
      ]
    ]))
    error_message = "A delivery source is a gateway outside the gateway pattern of the rl-gateway-trace-delivery policy."
  }
}

run "names_are_covered_by_the_apply_roles_grants" {
  command = plan

  # The apply role creates log groups and delivery sources and destinations only under these patterns.
  assert {
    condition = alltrue([
      for kind in ["cases", "live"] : anytrue([
        for resource in flatten([
          for s in jsondecode(file("../bootstrap/tests/golden/rl-apply.json")).inline_policies["rl-apply"].Statement :
          flatten([s.Resource]) if contains(flatten([s.Action]), "logs:CreateLogGroup")
        ]) : startswith("arn:aws:logs:eu-north-1:111122223333:log-group:${output.gateway_deliveries[kind].log_group.name}", split("*", resource)[0])
      ])
    ])
    error_message = "The apply role may not create a gateway log group."
  }

  assert {
    condition = alltrue([
      for kind in ["cases", "live"] : anytrue([
        for resource in flatten([
          for s in jsondecode(file("../bootstrap/tests/golden/rl-apply.json")).inline_policies["rl-apply"].Statement :
          flatten([s.Resource]) if contains(flatten([s.Action]), "logs:PutDeliverySource")
        ]) : startswith("arn:aws:logs:eu-north-1:111122223333:delivery-source:${output.gateway_deliveries[kind].sources.logs.name}", split("*", resource)[0])
      ])
    ])
    error_message = "The apply role may not create the delivery sources of a gateway."
  }

  assert {
    condition = alltrue([
      for kind in ["cases", "live"] : anytrue([
        for resource in flatten([
          for s in jsondecode(file("../bootstrap/tests/golden/rl-apply.json")).inline_policies["rl-apply"].Statement :
          flatten([s.Resource]) if contains(flatten([s.Action]), "logs:PutDeliveryDestination")
        ]) : startswith("arn:aws:logs:eu-north-1:111122223333:delivery-destination:${output.gateway_deliveries[kind].destinations.traces.name}", split("*", resource)[0])
      ])
    ])
    error_message = "The apply role may not create the delivery destinations of a gateway."
  }

  # A delivery with its own list of fields is changed in place, on an ID the service made up.
  assert {
    condition = alltrue([
      for kind in ["cases", "live"] : output.gateway_deliveries[kind].deliveries.logs.record_fields == null || anytrue([
        for resource in flatten([
          for s in jsondecode(file("../bootstrap/tests/golden/rl-apply.json")).inline_policies["rl-apply"].Statement :
          flatten([s.Resource]) if contains(flatten([s.Action]), "logs:UpdateDeliveryConfiguration")
        ]) : startswith("arn:aws:logs:eu-north-1:111122223333:delivery:x", split("*", resource)[0])
      ])
    ])
    error_message = "The apply role may not change the fields of a delivery."
  }
}

run "turning_the_switch_off_removes_every_delivery" {
  command = plan

  variables {
    gateway_deliveries = false
  }

  assert {
    condition     = output.gateway_deliveries.cases == null && output.gateway_deliveries.live == null
    error_message = "gateway_deliveries = false leaves no log group and no delivery."
  }
}
