output "runtime_id" {
  description = "Runtime ID: the name plus ten characters."
  value       = aws_bedrockagentcore_agent_runtime.this.agent_runtime_id
}

output "runtime_arn" {
  value = aws_bedrockagentcore_agent_runtime.this.agent_runtime_arn
}

output "runtime_version" {
  description = "The version this apply created or kept; live_version is raised to it by a pull request."
  value       = aws_bedrockagentcore_agent_runtime.this.agent_runtime_version
}

output "live_endpoint_arn" {
  value = aws_bedrockagentcore_agent_runtime_endpoint.live.agent_runtime_endpoint_arn
}

# Settings from configuration only; the tests of infra-agent/ check them.
output "settings" {
  description = "Runtime, endpoint, log group and alarm settings, for the tests."
  value = {
    name                  = aws_bedrockagentcore_agent_runtime.this.agent_runtime_name
    role_arn              = aws_bedrockagentcore_agent_runtime.this.role_arn
    platform_version      = aws_bedrockagentcore_agent_runtime.this.platform_version
    runtime               = one(one(aws_bedrockagentcore_agent_runtime.this.agent_runtime_artifact).code_configuration).runtime
    entry_point           = one(one(aws_bedrockagentcore_agent_runtime.this.agent_runtime_artifact).code_configuration).entry_point
    s3                    = one(one(one(one(aws_bedrockagentcore_agent_runtime.this.agent_runtime_artifact).code_configuration).code).s3)
    network_mode          = one(aws_bedrockagentcore_agent_runtime.this.network_configuration).network_mode
    has_authorizer        = length(aws_bedrockagentcore_agent_runtime.this.authorizer_configuration) > 0
    lifecycle             = aws_bedrockagentcore_agent_runtime.this.lifecycle_configuration
    environment_variables = aws_bedrockagentcore_agent_runtime.this.environment_variables
    tags                  = aws_bedrockagentcore_agent_runtime.this.tags
    endpoint = {
      name    = aws_bedrockagentcore_agent_runtime_endpoint.live.name
      version = aws_bedrockagentcore_agent_runtime_endpoint.live.agent_runtime_version
    }
    log_group = {
      name              = aws_cloudwatch_log_group.runtime.name
      retention_in_days = aws_cloudwatch_log_group.runtime.retention_in_days
    }
    default_log_group = {
      name              = aws_cloudwatch_log_group.default_endpoint.name
      retention_in_days = aws_cloudwatch_log_group.default_endpoint.retention_in_days
      tags              = aws_cloudwatch_log_group.default_endpoint.tags
    }
    metric_filters = {
      for key, filter in aws_cloudwatch_log_metric_filter.this : key => {
        name      = filter.name
        pattern   = filter.pattern
        namespace = one(filter.metric_transformation).namespace
        dimension = one(filter.metric_transformation).dimensions
      }
    }
    alarm = {
      name      = aws_cloudwatch_metric_alarm.tokens.alarm_name
      namespace = aws_cloudwatch_metric_alarm.tokens.namespace
      metric    = aws_cloudwatch_metric_alarm.tokens.metric_name
      period    = aws_cloudwatch_metric_alarm.tokens.period
    }
  }
}
