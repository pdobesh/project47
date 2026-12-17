variable "region" {
  description = "The one region of the lab. Bucket names and the role patterns in bootstrap/ use it."
  type        = string
  default     = "eu-north-1"

  validation {
    condition     = can(regex("^[a-z]{2}(-[a-z]+)+-[0-9]$", var.region))
    error_message = "Region must look like eu-north-1."
  }
}

variable "project_tag" {
  description = "Value of the Project tag on every resource."
  type        = string
  default     = "aws-reliability-lab"
}

variable "cases_package" {
  description = "Zip of the cases tool function, relative to infra/. tools/apply.py builds it from the checkout it applies."
  type        = string
  default     = "../build/lambda/rl-tool-cases.zip"

  validation {
    condition     = fileexists(var.cases_package)
    error_message = "The function package is missing: run python tools/package_lambda.py cases first."
  }
}

variable "live_package" {
  description = "Zip of the live tool function, relative to infra/. tools/apply.py builds it from the checkout it applies."
  type        = string
  default     = "../build/lambda/rl-tool-live.zip"

  validation {
    condition     = fileexists(var.live_package)
    error_message = "The function package is missing: run python tools/package_lambda.py live first."
  }
}

variable "cases_policy_mode" {
  description = "Mode of the policy engine on the cases gateway (decision C5): LOG_ONLY until the live matrix passed (B6, 15 of 15 rows on 2026-12-17), ENFORCE since the pull request that changed this default. LOG_ONLY is the way back."
  type        = string
  default     = "ENFORCE"

  validation {
    condition     = contains(["LOG_ONLY", "ENFORCE"], var.cases_policy_mode)
    error_message = "cases_policy_mode is LOG_ONLY or ENFORCE."
  }
}

variable "gateway_deliveries" {
  description = "Deliver both gateways' application logs and traces (Phase B5, decision O1). Traces need Transaction Search from bootstrap/. Turning this off removes the deliveries, the log groups and their logs."
  type        = bool
  default     = true
}

variable "mcp_version" {
  description = "MCP protocol version of the gateways (decision T2). 2025-11-25 is the newest version of the initialize handshake: clients of either era accept it, and a 2026-07-28 client in auto mode falls back to it."
  type        = string
  default     = "2025-11-25"
}
