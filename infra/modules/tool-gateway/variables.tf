variable "name" {
  description = "Gateway name, rl-tools-<kind>. The role policies in bootstrap/ match gateway/<name>-*."
  type        = string

  validation {
    condition     = can(regex("^rl-tools-[a-z]+$", var.name))
    error_message = "The gateway name is rl-tools-<lower-case letters>: bootstrap/ grants gateway/rl-tools-*."
  }
}

variable "target_name" {
  description = "Target name. MCP and Cedar see each tool as <target>___<tool> (decision T4)."
  type        = string

  validation {
    condition     = can(regex("^[a-z]+$", var.target_name))
    error_message = "The target name is lower-case letters only, so <target>___<tool> splits on the first ___."
  }
}

variable "gateway_role_arn" {
  description = "Role the gateway assumes to call the function and the policy engine (bootstrap/, path /rl/)."
  type        = string
}

variable "function_name" {
  description = "Lambda function name, rl-tool-<kind>."
  type        = string

  validation {
    condition     = can(regex("^rl-tool-[a-z]+$", var.function_name))
    error_message = "The function name is rl-tool-<lower-case letters>: rl-apply manages function:rl-*."
  }
}

variable "function_role_arn" {
  description = "Execution role of the function (bootstrap/, path /rl/)."
  type        = string
}

variable "package" {
  description = "Path of the function's zip, built by tools/package_lambda.py."
  type        = string
}

variable "handler" {
  description = "Python handler of the function."
  type        = string
}

variable "environment" {
  description = "Environment variables of the function."
  type        = map(string)
  default     = {}
}

variable "tools" {
  description = "The tools of gateway/tools.schema.json: name, description, inputSchema (type object, properties, required)."
  type        = any
}

variable "mcp_version" {
  description = "The one MCP protocol version the gateway accepts (decision T2)."
  type        = string

  validation {
    # The versions CreateGateway accepted in the A1 probe.
    condition     = contains(["2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28"], var.mcp_version)
    error_message = "mcp_version must be one of the versions the service accepted in the A1 probe."
  }
}

variable "policy_engine" {
  description = "Policy engine ARN and mode (LOG_ONLY or ENFORCE), or null for no engine (Session A, decision C5)."
  type = object({
    arn  = string
    mode = string
  })
  default = null

  validation {
    condition     = var.policy_engine == null || contains(["LOG_ONLY", "ENFORCE"], try(var.policy_engine.mode, ""))
    error_message = "policy_engine.mode is LOG_ONLY or ENFORCE."
  }
}

variable "deliveries" {
  description = "Deliver the gateway's application logs to a log group and its traces to X-Ray (Phase B5, decision O1). Off for a module used on its own; infra/ turns it on for both gateways."
  type        = bool
  default     = false
}

variable "log_bodies" {
  description = "Keep the whole requests and responses of the tool calls in the application log (field body). Off for live evidence (decision O2). Turning it back on for a delivery that exists needs the full field list in deliveries.tf: null keeps what is deployed."
  type        = bool
  default     = false
}

variable "log_retention_days" {
  description = "Retention of the function's log group and of the gateway's log group."
  type        = number
  default     = 7
}

variable "tags" {
  description = "Tags of the gateway, the function and the log group. The gateway target takes none."
  type        = map(string)
}
