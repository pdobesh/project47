variable "region" {
  description = "The one region of the lab."
  type        = string
  default     = "eu-north-1"

  validation {
    condition     = var.region == "eu-north-1"
    error_message = "The account's SCP allows eu-north-1 only."
  }
}

variable "project_tag" {
  description = "Value of the Project tag on every resource."
  type        = string
  default     = "aws-reliability-lab"
}

variable "agent_runtime_name" {
  description = "Runtime name (decision T2). bootstrap/ grants rl-apply and the CI roles by this name."
  type        = string
  default     = "rl_agent"
}

variable "platform_version" {
  description = "V1 or V2, chosen by the owner (PLAN.md, section 4) and committed in agent.auto.tfvars. No default: a plan without it fails."
  type        = string
}

variable "live_version" {
  description = "Runtime version the endpoint live serves (decision T5), committed in agent.auto.tfvars. A pull request raises it after an apply made a new version, and lowers it to roll back."
  type        = string
}

variable "release_file" {
  description = "agent/release.json as tools/release_pr.py committed it: version, git SHA, zip hashes, S3 key and version ID, prompt hash, model ID."
  type        = string
  default     = "../agent/release.json"
}

variable "gateway_url_parameter" {
  description = "SSM parameter that infra/ writes with the URL of the live gateway (decision D7)."
  type        = string
  default     = "/rl/agent/gateway-url"
}

variable "cases_gateway_url_parameter" {
  description = "SSM parameter that infra/ writes with the URL of the cases gateway. Only the selfcheck mode of the runtime uses it (decision A8)."
  type        = string
  default     = "/rl/agent/cases-gateway-url"
}
