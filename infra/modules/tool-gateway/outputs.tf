output "gateway_id" {
  description = "Gateway ID, <name>-<10 characters>."
  value       = aws_bedrockagentcore_gateway.this.gateway_id
}

output "gateway_arn" {
  description = "Gateway ARN."
  value       = aws_bedrockagentcore_gateway.this.gateway_arn
}

output "gateway_url" {
  description = "MCP endpoint of the gateway (Phase A6)."
  value       = aws_bedrockagentcore_gateway.this.gateway_url
}

output "target_id" {
  description = "Target ID."
  value       = aws_bedrockagentcore_gateway_target.this.target_id
}

output "function_arn" {
  description = "Function ARN."
  value       = aws_lambda_function.this.arn
}

# The deliveries from configuration only (null when off), for infra/tests/deliveries.tftest.hcl.
output "deliveries" {
  description = "Log group, delivery sources, destinations and deliveries of the gateway, or null."
  value = var.deliveries ? {
    log_group = {
      name              = aws_cloudwatch_log_group.gateway[0].name
      retention_in_days = aws_cloudwatch_log_group.gateway[0].retention_in_days
      tags              = aws_cloudwatch_log_group.gateway[0].tags
    }
    sources = {
      for key, source in aws_cloudwatch_log_delivery_source.this : key => {
        name         = source.name
        log_type     = source.log_type
        resource_arn = source.resource_arn
        tags         = source.tags
      }
    }
    destinations = {
      logs = {
        name = aws_cloudwatch_log_delivery_destination.logs[0].name
        type = aws_cloudwatch_log_delivery_destination.logs[0].delivery_destination_type
        arn  = aws_cloudwatch_log_delivery_destination.logs[0].delivery_destination_configuration[0].destination_resource_arn
        tags = aws_cloudwatch_log_delivery_destination.logs[0].tags
      }
      traces = {
        name = aws_cloudwatch_log_delivery_destination.traces[0].name
        type = aws_cloudwatch_log_delivery_destination.traces[0].delivery_destination_type
        tags = aws_cloudwatch_log_delivery_destination.traces[0].tags
      }
    }
    deliveries = {
      logs = {
        source        = aws_cloudwatch_log_delivery.logs[0].delivery_source_name
        record_fields = var.log_bodies ? null : aws_cloudwatch_log_delivery.logs[0].record_fields
        tags          = aws_cloudwatch_log_delivery.logs[0].tags
      }
      traces = { source = aws_cloudwatch_log_delivery.traces[0].delivery_source_name, tags = aws_cloudwatch_log_delivery.traces[0].tags }
    }
  } : null
}

# Everything that decides who reaches what and how the tools behave, from configuration only, so a
# plan with the mocked provider knows every value (infra/tests/tool_gateway.tftest.hcl).
output "settings" {
  description = "Gateway, target, function and log group settings."
  value = {
    gateway = {
      name               = aws_bedrockagentcore_gateway.this.name
      role_arn           = aws_bedrockagentcore_gateway.this.role_arn
      authorizer_type    = aws_bedrockagentcore_gateway.this.authorizer_type
      protocol_type      = aws_bedrockagentcore_gateway.this.protocol_type
      supported_versions = aws_bedrockagentcore_gateway.this.protocol_configuration[0].mcp[0].supported_versions
      search_type        = aws_bedrockagentcore_gateway.this.protocol_configuration[0].mcp[0].search_type
      authorizers        = length(aws_bedrockagentcore_gateway.this.authorizer_configuration)
      interceptors       = length(aws_bedrockagentcore_gateway.this.interceptor_configuration)
      exception_level    = aws_bedrockagentcore_gateway.this.exception_level
      policy_engine      = aws_bedrockagentcore_gateway.this.policy_engine_configuration
      tags               = aws_bedrockagentcore_gateway.this.tags
    }
    target = {
      name                = aws_bedrockagentcore_gateway_target.this.name
      credential_provider = aws_bedrockagentcore_gateway_target.this.credential_provider_configuration[0]
      tools = [
        for tool in aws_bedrockagentcore_gateway_target.this.target_configuration[0].mcp[0].lambda[0].tool_schema[0].inline_payload : {
          name        = tool.name
          description = tool.description
          type        = tool.input_schema[0].type
          properties = {
            for p in tool.input_schema[0].property : p.name => { type = p.type, description = p.description, required = p.required }
          }
        }
      ]
    }
    function = {
      name          = aws_lambda_function.this.function_name
      role          = aws_lambda_function.this.role
      handler       = aws_lambda_function.this.handler
      runtime       = aws_lambda_function.this.runtime
      architectures = aws_lambda_function.this.architectures
      memory_size   = aws_lambda_function.this.memory_size
      timeout       = aws_lambda_function.this.timeout
      vpc           = length(aws_lambda_function.this.vpc_config)
      layers        = aws_lambda_function.this.layers
      environment   = aws_lambda_function.this.environment[0].variables
      log_group     = aws_lambda_function.this.logging_config[0].log_group
      tags          = aws_lambda_function.this.tags
    }
    log_group = {
      name              = aws_cloudwatch_log_group.function.name
      retention_in_days = aws_cloudwatch_log_group.function.retention_in_days
      tags              = aws_cloudwatch_log_group.function.tags
    }
  }
}
