# One tool gateway: AgentCore Gateway (AWS_IAM, MCP), one Lambda target and its function with its log
# group (PLAN.md, decisions T1, T2, T4, T5). infra/ uses the module twice: cases (Session A) and
# live (Session B). Roles are not created here: every IAM role is defined in bootstrap/ (decision I1),
# and this module takes their ARNs.
#
# Not set on purpose:
#   search_type        no semantic tool search; the agent calls tools by exact name.
#   authorizer_configuration  AWS_IAM needs none; a JWT authorizer would bring Cognito in.
#   exception_level    no debug detail in error responses.
#   vpc_config         the function reads S3 over the public endpoint; no VPC, no NAT.
#   lambda permission  the gateway calls the function with its own role (gateway_iam_role), not
#                      through a resource policy on the function.
# The policy engine is the variable policy_engine (an ARN and a mode, or null): the engine and its
# policies are created in infra/policy_engine.tf, once for both gateways. The gateway's log and trace
# deliveries are in deliveries.tf (Phase B5), on when var.deliveries is true.

resource "aws_cloudwatch_log_group" "function" {
  name              = "/aws/lambda/${var.function_name}"
  retention_in_days = var.log_retention_days
  tags              = var.tags
}

resource "aws_lambda_function" "this" {
  function_name    = var.function_name
  description      = "Tool function of gateway ${var.name}, target ${var.target_name} (project46, Brief 6)."
  role             = var.function_role_arn
  handler          = var.handler
  runtime          = "python3.12"
  architectures    = ["arm64"]
  memory_size      = 256
  timeout          = 30
  filename         = var.package
  source_code_hash = filebase64sha256(var.package)
  publish          = false

  environment {
    variables = var.environment
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.function.name
  }

  tags = var.tags
}

resource "aws_bedrockagentcore_gateway" "this" {
  name            = var.name
  description     = "Tool gateway ${var.name} (project46, Brief 6). AWS_IAM, MCP ${var.mcp_version}."
  role_arn        = var.gateway_role_arn
  authorizer_type = "AWS_IAM"
  protocol_type   = "MCP"

  protocol_configuration {
    mcp {
      supported_versions = [var.mcp_version]
    }
  }

  dynamic "policy_engine_configuration" {
    for_each = var.policy_engine == null ? [] : [var.policy_engine]
    content {
      arn  = policy_engine_configuration.value.arn
      mode = policy_engine_configuration.value.mode
    }
  }

  tags = var.tags
}

# The tool schemas come from gateway/tools.schema.json as they are; `required` there is a list, here a
# flag per property.
resource "aws_bedrockagentcore_gateway_target" "this" {
  name               = var.target_name
  description        = "Function ${var.function_name}: ${join(", ", [for tool in var.tools : tool.name])}."
  gateway_identifier = aws_bedrockagentcore_gateway.this.gateway_id

  credential_provider_configuration {
    gateway_iam_role {}
  }

  target_configuration {
    mcp {
      lambda {
        lambda_arn = aws_lambda_function.this.arn

        tool_schema {
          dynamic "inline_payload" {
            for_each = var.tools
            content {
              name        = inline_payload.value.name
              description = inline_payload.value.description

              input_schema {
                type = inline_payload.value.inputSchema.type

                dynamic "property" {
                  for_each = inline_payload.value.inputSchema.properties
                  content {
                    name        = property.key
                    type        = property.value.type
                    description = property.value.description
                    required    = contains(inline_payload.value.inputSchema.required, property.key)
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
