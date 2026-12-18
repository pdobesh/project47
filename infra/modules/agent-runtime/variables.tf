variable "name" {
  description = "Runtime name (decision T2): rl_agent. The runtime ID is this name plus ten random characters; bootstrap/ grants by that pattern."
  type        = string

  validation {
    condition     = can(regex("^[a-zA-Z][a-zA-Z0-9_]{0,38}$", var.name))
    error_message = "The runtime name takes letters, digits and underscores, starting with a letter, at most 39 characters."
  }
}

variable "role_arn" {
  description = "Execution role of the runtime: rl-agent from bootstrap/."
  type        = string

  validation {
    condition     = can(regex("^arn:aws:iam::[0-9]{12}:role/rl/rl-agent$", var.role_arn))
    error_message = "The execution role must be role/rl/rl-agent."
  }
}

variable "platform_version" {
  description = "V1 or V2. No default on purpose (PLAN.md, risk 23): the service default changed in December 2026 and the provider documentation still says V1."
  type        = string

  validation {
    condition     = contains(["V1", "V2"], var.platform_version)
    error_message = "The platform version is V1 or V2."
  }
}

variable "artifact" {
  description = "The released zip (decision P4, from agent/release.json): bucket, full S3 key, version ID and the SHA-256 of the zip in base64, which is how S3 reports it."
  type = object({
    bucket        = string
    key           = string
    version_id    = string
    sha256_base64 = string
  })

  validation {
    condition     = can(regex("^agent/[A-Za-z0-9._/-]+\\.zip$", var.artifact.key))
    error_message = "The zip key must be agent/<name>.zip in the artifacts bucket."
  }

  validation {
    condition     = can(regex("^[A-Za-z0-9+/]{43}=$", var.artifact.sha256_base64))
    error_message = "sha256_base64 must be the base64 form of a SHA-256 (44 characters)."
  }
}

variable "live_version" {
  description = "Runtime version the endpoint live serves (decision T5). A committed number, never the runtime's own computed version: that would make live follow the newest version, which is what DEFAULT does."
  type        = string

  validation {
    condition     = can(regex("^[1-9][0-9]*$", var.live_version))
    error_message = "live_version is a runtime version number such as 1."
  }
}

variable "environment" {
  description = "Environment of the runtime (decision T2): release data and the two gateway URLs. Environment variables are limited to 4 KB in total."
  type = object({
    gateway_url       = string
    cases_gateway_url = string
    model_id          = string
    region            = string
    release           = string
    prompt_hash       = string
  })

  validation {
    condition     = can(regex("^https://rl-tools-live-[a-z0-9]{10}\\.gateway\\.bedrock-agentcore\\.eu-north-1\\.amazonaws\\.com/mcp$", var.environment.gateway_url))
    error_message = "RL_GATEWAY_URL must be the live gateway in eu-north-1."
  }

  validation {
    condition     = can(regex("^https://rl-tools-cases-[a-z0-9]{10}\\.gateway\\.bedrock-agentcore\\.eu-north-1\\.amazonaws\\.com/mcp$", var.environment.cases_gateway_url))
    error_message = "RL_CASES_GATEWAY_URL must be the cases gateway in eu-north-1 (selfcheck only)."
  }

  validation {
    condition     = var.environment.region == "eu-north-1"
    error_message = "The lab runs in eu-north-1 only."
  }

  validation {
    condition     = can(regex("^[a-f0-9]{64}$", var.environment.prompt_hash))
    error_message = "prompt_hash is a SHA-256 in hex."
  }
}

variable "log_retention_days" {
  description = "Retention of the runtime log group (decision O3)."
  type        = number
  default     = 14
}

variable "token_alarm_threshold" {
  description = "Tokens per five minutes above which the alarm fires (decision O3). One run is capped at 40 000 tokens."
  type        = number
  default     = 200000
}

variable "tags" {
  description = "Tags of every resource: Project, Repo and ManagedBy (CLAUDE.md)."
  type        = map(string)
}
