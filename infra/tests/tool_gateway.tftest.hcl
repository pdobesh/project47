# Module tool-gateway, cases instance (Phase A5), with a mocked provider: no AWS credentials, no
# network calls to AWS. CI runs it on every pull request that touches infra/.
#
# The asserts read output.gateway_settings, which holds configuration only, so every value is known
# at plan time. They check the brief's settings (AWS_IAM, MCP, no search, timeout 30, no VPC,
# retention 7), the tool schema against gateway/tools.schema.json, and the names against the role
# policies in bootstrap/'s golden files, which are rendered for the same account 111122223333.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "111122223333"
      arn        = "arn:aws:iam::111122223333:user/reader"
      user_id    = "reader"
    }
  }
}

variables {
  cases_package = "tests/fixtures/package.placeholder"
  live_package  = "tests/fixtures/package.placeholder"
}

run "gateway_is_iam_mcp_without_search" {
  command = plan

  assert {
    condition = (
      output.gateway_settings.cases.gateway.name == "rl-tools-cases"
      && output.gateway_settings.cases.gateway.authorizer_type == "AWS_IAM"
      && output.gateway_settings.cases.gateway.authorizers == 0
      && output.gateway_settings.cases.gateway.protocol_type == "MCP"
    )
    error_message = "The cases gateway is rl-tools-cases, AWS_IAM without an authorizer configuration, protocol MCP."
  }

  assert {
    condition     = output.gateway_settings.cases.gateway.supported_versions == toset(["2025-11-25"])
    error_message = "The gateway accepts exactly one MCP version, 2025-11-25 (decision T2)."
  }

  assert {
    condition     = output.gateway_settings.cases.gateway.search_type == null
    error_message = "No search type: the agent calls tools by exact name (decision T2)."
  }

  assert {
    condition = (
      length(output.gateway_settings.cases.gateway.policy_engine) == 1
      && output.gateway_settings.cases.gateway.policy_engine[0].mode == "ENFORCE"
      && output.gateway_settings.cases.gateway.interceptors == 0
      && output.gateway_settings.cases.gateway.exception_level == null
    )
    error_message = "Session B: the policy engine in ENFORCE since B6 (decision C5; tests/policies.tftest.hcl checks it), no interceptor, no debug detail in errors."
  }
}

run "function_settings_of_decision_t5" {
  command = plan

  assert {
    condition = (
      output.gateway_settings.cases.function.runtime == "python3.12"
      && jsonencode(output.gateway_settings.cases.function.architectures) == jsonencode(["arm64"])
      && output.gateway_settings.cases.function.memory_size == 256
      && output.gateway_settings.cases.function.timeout == 30
    )
    error_message = "The function is Python 3.12 on arm64 with 256 MB and a 30-second timeout."
  }

  assert {
    condition     = output.gateway_settings.cases.function.vpc == 0 && output.gateway_settings.cases.function.layers == null
    error_message = "No VPC and no layer: the zip holds everything the function runs."
  }

  assert {
    condition = (
      output.gateway_settings.cases.function.handler == "gateway.functions.cases.handler.lambda_handler"
      && jsonencode(output.gateway_settings.cases.function.environment) == jsonencode({ EVIDENCE_BUCKET = "rl-evidence-111122223333-eu-north-1" })
    )
    error_message = "Handler of the zip layout (tools/package_lambda.py) and the evidence bucket as its only setting."
  }

  assert {
    condition = (
      output.gateway_settings.cases.log_group.name == "/aws/lambda/rl-tool-cases"
      && output.gateway_settings.cases.log_group.retention_in_days == 7
      && output.gateway_settings.cases.function.log_group == output.gateway_settings.cases.log_group.name
    )
    error_message = "The function logs to its own log group, created here with 7 days of retention."
  }
}

run "target_serves_exactly_the_tool_schema" {
  command = plan

  assert {
    condition     = output.gateway_settings.cases.target.name == "cases"
    error_message = "The target is named cases, so MCP and Cedar see cases___<tool> (decision T4)."
  }

  assert {
    condition = (
      length(output.gateway_settings.cases.target.credential_provider.gateway_iam_role) == 1
      && length(output.gateway_settings.cases.target.credential_provider.caller_iam_credentials) == 0
      && length(output.gateway_settings.cases.target.credential_provider.api_key) == 0
      && length(output.gateway_settings.cases.target.credential_provider.oauth) == 0
      && length(output.gateway_settings.cases.target.credential_provider.jwt_passthrough) == 0
    )
    error_message = "The gateway calls the function with its own role, and with nothing else."
  }

  assert {
    condition = jsonencode(output.gateway_settings.cases.target.tools) == jsonencode([
      for tool in jsondecode(file("../gateway/tools.schema.json")).tools : {
        name        = tool.name
        description = tool.description
        type        = tool.inputSchema.type
        properties = {
          for name, p in tool.inputSchema.properties : name => {
            type        = p.type
            description = p.description
            required    = contains(tool.inputSchema.required, name)
          }
        }
      }
    ])
    error_message = "The target's tool schema differs from gateway/tools.schema.json."
  }
}

run "names_match_the_role_policies_in_bootstrap" {
  command = plan

  assert {
    condition = (
      output.gateway_settings.cases.gateway.role_arn == "arn:aws:iam::111122223333:role/rl/rl-gateway-cases"
      && output.gateway_settings.cases.function.role == "arn:aws:iam::111122223333:role/rl/rl-tool-cases"
    )
    error_message = "The gateway and the function use their roles from bootstrap/, path /rl/."
  }

  # rl-gateway-cases trusts only gateways named rl-tools-cases-<id> and may invoke only rl-tool-cases.
  assert {
    condition = (
      jsondecode(file("../bootstrap/tests/golden/rl-gateway-cases.json")).trust_policy.Statement[0].Condition.ArnLike["aws:SourceArn"]
      == "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/${output.gateway_settings.cases.gateway.name}-*"
      && contains(
        flatten([for s in jsondecode(file("../bootstrap/tests/golden/rl-gateway-cases.json")).inline_policies["rl-gateway-cases"].Statement : flatten([s.Resource]) if s.Sid == "InvokeCasesTool"]),
        "arn:aws:lambda:eu-north-1:111122223333:function:${output.gateway_settings.cases.function.name}"
      )
    )
    error_message = "bootstrap/ lets rl-gateway-cases serve another gateway or invoke another function than infra/ creates."
  }

  assert {
    condition = contains(
      flatten([for s in jsondecode(file("../bootstrap/tests/golden/rl-tool-cases.json")).inline_policies["rl-tool-cases"].Statement : flatten([s.Resource]) if s.Sid == "OwnLogs"]),
      "arn:aws:logs:eu-north-1:111122223333:log-group:${output.gateway_settings.cases.log_group.name}:*"
    )
    error_message = "bootstrap/ lets rl-tool-cases write another log group than the one infra/ creates."
  }

  assert {
    condition = contains(
      flatten([for s in jsondecode(file("../bootstrap/tests/golden/rl-triage.json")).inline_policies["rl-triage"].Statement : flatten([s.Resource])]),
      "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/${output.gateway_settings.cases.gateway.name}-*"
    )
    error_message = "bootstrap/ lets rl-triage invoke another gateway than the cases gateway infra/ creates."
  }

  assert {
    condition = (
      jsonencode(output.gateway_settings.cases.gateway.tags) == jsonencode(local.tags)
      && jsonencode(output.gateway_settings.cases.function.tags) == jsonencode(local.tags)
      && jsonencode(output.gateway_settings.cases.log_group.tags) == jsonencode(local.tags)
    )
    error_message = "Gateway, function and log group carry the lab tags; CreateGateway is allowed only with Project in the request."
  }
}

run "a_missing_package_stops_the_plan" {
  command = plan

  variables {
    cases_package = "tests/fixtures/missing.zip"
  }

  expect_failures = [var.cases_package]
}

# The module on its own: the policy engine block of Session B and the input checks.
run "module_attaches_a_policy_engine_when_given_one" {
  command = plan

  module {
    source = "./modules/tool-gateway"
  }

  variables {
    name              = "rl-tools-live"
    target_name       = "live"
    gateway_role_arn  = "arn:aws:iam::111122223333:role/rl/rl-gateway-live"
    function_name     = "rl-tool-live"
    function_role_arn = "arn:aws:iam::111122223333:role/rl/rl-tool-live"
    package           = "tests/fixtures/package.placeholder"
    handler           = "gateway.functions.live.handler.lambda_handler"
    tools             = jsondecode(file("../gateway/tools.schema.json")).tools
    mcp_version       = "2025-11-25"
    policy_engine     = { arn = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_tools-abcdefghij", mode = "ENFORCE" }
    tags              = { Project = "aws-reliability-lab" }
  }

  assert {
    condition     = jsonencode(output.settings.gateway.policy_engine) == jsonencode([{ arn = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_tools-abcdefghij", mode = "ENFORCE" }])
    error_message = "A given policy engine is attached with its mode."
  }
}

run "module_refuses_names_versions_and_modes_outside_the_rules" {
  command = plan

  module {
    source = "./modules/tool-gateway"
  }

  variables {
    name              = "tools-cases"
    target_name       = "cases_x"
    gateway_role_arn  = "arn:aws:iam::111122223333:role/rl/rl-gateway-cases"
    function_name     = "cases-tool"
    function_role_arn = "arn:aws:iam::111122223333:role/rl/rl-tool-cases"
    package           = "tests/fixtures/package.placeholder"
    handler           = "gateway.functions.cases.handler.lambda_handler"
    tools             = jsondecode(file("../gateway/tools.schema.json")).tools
    mcp_version       = "2024-11-05"
    policy_engine     = { arn = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:policy-engine/rl_tools-abcdefghij", mode = "AUDIT" }
    tags              = { Project = "aws-reliability-lab" }
  }

  expect_failures = [var.name, var.target_name, var.function_name, var.mcp_version, var.policy_engine]
}
