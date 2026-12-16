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

variable "mcp_version" {
  description = "MCP protocol version of the gateways (decision T2). 2025-11-25 is the newest version of the initialize handshake: clients of either era accept it, and a 2026-07-28 client in auto mode falls back to it."
  type        = string
  default     = "2025-11-25"
}
