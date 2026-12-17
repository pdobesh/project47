variable "reader_principal_arns" {
  description = "IAM users or roles that may assume rl-plan and rl-triage: the owner's local read-only identity."
  type        = list(string)

  validation {
    condition     = length(var.reader_principal_arns) > 0
    error_message = "Give at least one principal ARN."
  }

  validation {
    condition = alltrue([
      for arn in var.reader_principal_arns :
      can(regex("^arn:aws:iam::[0-9]{12}:(user|role)/[A-Za-z0-9+=,.@_/-]+$", arn))
    ])
    error_message = "Each entry must be the ARN of one IAM user or role. Account roots (:root) and wildcards are not allowed."
  }
}

variable "apply_principal_arns" {
  description = "IAM users or roles that may assume rl-apply: the owner's admin identity."
  type        = list(string)

  validation {
    condition     = length(var.apply_principal_arns) > 0
    error_message = "Give at least one principal ARN."
  }

  validation {
    condition = alltrue([
      for arn in var.apply_principal_arns :
      can(regex("^arn:aws:iam::[0-9]{12}:(user|role)/[A-Za-z0-9+=,.@_/-]+$", arn))
    ])
    error_message = "Each entry must be the ARN of one IAM user or role. Account roots (:root) and wildcards are not allowed."
  }
}

variable "region" {
  description = "The one region of the lab. Every resource pattern and region condition uses it."
  type        = string
  default     = "eu-north-1"

  validation {
    condition     = can(regex("^[a-z]{2}(-[a-z]+)+-[0-9]$", var.region))
    error_message = "Region must look like eu-north-1."
  }
}

variable "model_id" {
  description = "The one foundation model rl-triage may invoke (on-demand, not an inference profile)."
  type        = string
  default     = "amazon.nova-lite-v1:0"

  validation {
    # Exactly one dot (provider.model): rejects geo profile IDs such as eu.amazon.nova-lite-v1:0.
    condition     = can(regex("^[a-z0-9-]+\\.[A-Za-z0-9:-]+$", var.model_id))
    error_message = "Model ID must be a single foundation model ID such as amazon.nova-lite-v1:0, without wildcards or a geo prefix."
  }
}

variable "agent_runtime_name" {
  description = "Name of the Brief 7 agent runtime (infra-agent/ uses the same name). rl-agent trusts AgentCore Runtime only for runtime/<name>-*; the deploy roles manage only runtime/<name>-*."
  type        = string
  default     = "rl_agent"

  validation {
    # AgentCore runtime names: a letter, then letters, digits and underscores (no hyphen), at most 48.
    condition     = can(regex("^[a-zA-Z][a-zA-Z0-9_]{0,47}$", var.agent_runtime_name))
    error_message = "A runtime name is a letter followed by up to 47 letters, digits or underscores."
  }
}

variable "state_bucket" {
  description = "Shared Terraform state bucket. Empty means the account's convention tfstate-<account>-<region>."
  type        = string
  default     = ""
}

variable "project_tag" {
  description = "Value of the Project tag. rl-apply may create gateways and policy engines only with this tag."
  type        = string
  default     = "aws-reliability-lab"
}

variable "reader_source_profile" {
  description = "AWS CLI profile whose credentials assume rl-plan and rl-triage (written into the printed config snippet)."
  type        = string
  default     = "default"
}

variable "apply_source_profile" {
  description = "AWS CLI profile whose credentials assume rl-apply (written into the printed config snippet)."
  type        = string
  default     = "tf-admin"
}

variable "aws_config_ca_bundle" {
  description = "Optional ca_bundle path written into the printed config snippet (needed behind a TLS-inspecting proxy). Keep it in the gitignored terraform.tfvars."
  type        = string
  default     = ""
}

# The GitHub repository whose Actions may assume the /rl/ci/ roles (PLAN.md decision D1). Public
# identifiers, not secrets. The numeric IDs come from the repository's OIDC subject format
# (repos/pdobesh/project47/actions/oidc/customization/sub: use_default, immutable subject).
variable "github_owner" {
  description = "Owner of the repository whose workflows may assume the CI roles."
  type        = string
  default     = "pdobesh"
}

variable "github_owner_id" {
  description = "Numeric ID of github_owner, as in the immutable OIDC subject."
  type        = string
  default     = "354404008"

  validation {
    condition     = can(regex("^[0-9]+$", var.github_owner_id))
    error_message = "The owner ID is a number."
  }
}

variable "github_repo" {
  description = "Repository whose workflows may assume the CI roles."
  type        = string
  default     = "project47"
}

variable "github_repo_id" {
  description = "Numeric ID of github_repo, as in the immutable OIDC subject."
  type        = string
  default     = "1499406547"

  validation {
    condition     = can(regex("^[0-9]+$", var.github_repo_id))
    error_message = "The repository ID is a number."
  }
}
