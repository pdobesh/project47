# The policy engine, its four Cedar policies and the live gateway (Phase B3), with a mocked provider:
# no AWS credentials, no network calls to AWS. CI runs it on every pull request that touches infra/.
#
# The gateway ARNs and the engine ARN are computed by AWS, so the plan is given the same fixed values
# as gateway/policies/render.py. Each statement Terraform renders must then equal its golden file in
# gateway/tests/rendered/, which gateway/tests/test_policies.py compares with the Python render: the
# text that is tested offline is the text that is deployed (decision C2).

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

run "each_statement_is_its_golden_render" {
  command = plan

  assert {
    condition = sort(keys(output.policy_documents.policies)) == sort([
      for path in fileset("${path.module}/../gateway/policies", "*.cedar.tftpl") : trimsuffix(path, ".cedar.tftpl")
    ])
    error_message = "Every template in gateway/policies/ is one policy, and every policy has its template."
  }

  assert {
    condition = alltrue([
      for name, policy in output.policy_documents.policies :
      jsonencode(policy.statements) == jsonencode([[file("${path.module}/../gateway/tests/rendered/${name}.cedar")]])
    ])
    error_message = "A rendered statement differs from gateway/tests/rendered/<name>.cedar: run python -m gateway.policies.render --check."
  }

  assert {
    condition     = alltrue([for name, policy in output.policy_documents.policies : policy.name == name && policy.validation_mode == "FAIL_ON_ANY_FINDINGS"])
    error_message = "Every policy keeps the default validation, FAIL_ON_ANY_FINDINGS (decision C3)."
  }

  assert {
    condition     = alltrue([for name, policy in output.policy_documents.policies : length(policy.description) > 0])
    error_message = "Every policy says in its description who may call which tool."
  }
}

run "one_engine_on_both_gateways_live_enforces" {
  command = plan

  assert {
    condition = (
      output.policy_documents.engine.name == "rl_tools"
      && output.policy_documents.engine.tags == tomap({ Project = "aws-reliability-lab", Repo = "project47", ManagedBy = "terraform-infra" })
    )
    error_message = "One engine rl_tools (decision C1), with the lab's tags: CreatePolicyEngine is allowed only with Project in the request."
  }

  assert {
    condition = jsonencode(output.gateway_settings.cases.gateway.policy_engine) == jsonencode([{
      arn  = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_tools-abcdefghij"
      mode = "ENFORCE"
    }])
    error_message = "The cases gateway uses the engine in ENFORCE since the live matrix passed in LOG_ONLY (B6, decision C5)."
  }

  assert {
    condition = jsonencode(output.gateway_settings.live.gateway.policy_engine) == jsonencode([{
      arn  = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_tools-abcdefghij"
      mode = "ENFORCE"
    }])
    error_message = "The live gateway is created in ENFORCE with the engine attached, so it fails closed (decision C5)."
  }
}

run "cases_mode_takes_only_the_two_modes" {
  command = plan

  variables {
    cases_policy_mode = "AUDIT"
  }

  expect_failures = [var.cases_policy_mode]
}

run "live_gateway_matches_the_live_roles_in_bootstrap" {
  command = plan

  assert {
    condition = (
      output.gateway_settings.live.gateway.name == "rl-tools-live"
      && output.gateway_settings.live.gateway.authorizer_type == "AWS_IAM"
      && output.gateway_settings.live.gateway.protocol_type == "MCP"
      && output.gateway_settings.live.gateway.supported_versions == toset(["2025-11-25"])
      && output.gateway_settings.live.gateway.search_type == null
      && output.gateway_settings.live.target.name == "live"
    )
    error_message = "The live gateway is rl-tools-live, AWS_IAM, MCP 2025-11-25, no search, target live."
  }

  assert {
    condition = (
      output.gateway_settings.live.gateway.role_arn == "arn:aws:iam::111122223333:role/rl/rl-gateway-live"
      && output.gateway_settings.live.function.role == "arn:aws:iam::111122223333:role/rl/rl-tool-live"
      && output.gateway_settings.live.function.name == "rl-tool-live"
      && output.gateway_settings.live.function.handler == "gateway.functions.live.handler.lambda_handler"
      && jsonencode(output.gateway_settings.live.function.environment) == jsonencode({ EVIDENCE_BUCKET = "rl-evidence-111122223333-eu-north-1" })
    )
    error_message = "The live gateway and function use their roles from bootstrap/, the live handler and the evidence bucket."
  }

  # rl-gateway-live trusts only gateways named rl-tools-live-<id> and may invoke only rl-tool-live.
  assert {
    condition = (
      jsondecode(file("../bootstrap/tests/golden/rl-gateway-live.json")).trust_policy.Statement[0].Condition.ArnLike["aws:SourceArn"]
      == "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/${output.gateway_settings.live.gateway.name}-*"
      && contains(
        flatten([for s in jsondecode(file("../bootstrap/tests/golden/rl-gateway-live.json")).inline_policies["rl-gateway-live"].Statement : flatten([s.Resource]) if s.Sid == "InvokeLiveTool"]),
        "arn:aws:lambda:eu-north-1:111122223333:function:${output.gateway_settings.live.function.name}"
      )
    )
    error_message = "bootstrap/ lets rl-gateway-live serve another gateway or invoke another function than infra/ creates."
  }

  assert {
    condition = contains(
      flatten([for s in jsondecode(file("../bootstrap/tests/golden/rl-tool-live.json")).inline_policies["rl-tool-live"].Statement : flatten([s.Resource]) if s.Sid == "OwnLogs"]),
      "arn:aws:logs:eu-north-1:111122223333:log-group:${output.gateway_settings.live.log_group.name}:*"
    )
    error_message = "bootstrap/ lets rl-tool-live write another log group than the one infra/ creates."
  }

  # rl-agent reaches both gateways; rl-triage only the cases gateway (matrix rows 13 and 14).
  assert {
    condition = (
      contains(
        flatten([for s in jsondecode(file("../bootstrap/tests/golden/rl-agent.json")).inline_policies["rl-agent"].Statement : flatten([s.Resource]) if s.Sid == "InvokeBothGateways"]),
        "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/${output.gateway_settings.live.gateway.name}-*"
      )
      && !contains(
        flatten([for s in jsondecode(file("../bootstrap/tests/golden/rl-triage.json")).inline_policies["rl-triage"].Statement : flatten([s.Resource])]),
        "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/${output.gateway_settings.live.gateway.name}-*"
      )
    )
    error_message = "IAM must let rl-agent and not rl-triage reach the live gateway."
  }

  # The engine's name fits the patterns of the gateway roles, the apply role and the plan role.
  assert {
    condition = alltrue([
      for role in ["rl-gateway-cases", "rl-gateway-live"] : contains(
        flatten([for s in jsondecode(file("../bootstrap/tests/golden/${role}.json")).inline_policies[role].Statement : flatten([s.Resource]) if s.Sid == "ReadPolicyEngine"]),
        "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/${output.policy_documents.engine.name}*"
      )
    ])
    error_message = "The gateway roles may read another engine than infra/ creates."
  }

  assert {
    condition = (
      jsonencode(output.gateway_settings.live.gateway.tags) == jsonencode(local.tags)
      && jsonencode(output.gateway_settings.live.function.tags) == jsonencode(local.tags)
      && jsonencode(output.gateway_settings.live.log_group.tags) == jsonencode(local.tags)
    )
    error_message = "Gateway, function and log group of the live gateway carry the lab tags."
  }
}

run "a_missing_live_package_stops_the_plan" {
  command = plan

  variables {
    live_package = "tests/fixtures/missing.zip"
  }

  expect_failures = [var.live_package]
}

run "cases_can_go_back_to_log_only" {
  command = plan

  variables {
    cases_policy_mode = "LOG_ONLY"
  }

  assert {
    condition     = output.gateway_settings.cases.gateway.policy_engine[0].mode == "LOG_ONLY"
    error_message = "LOG_ONLY is the way back for the cases gateway (decision C5): one variable, no other change."
  }
}
