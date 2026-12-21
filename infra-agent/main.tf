# The root of the agent runtime (PLAN.md, decisions T1 to T6 and D3): one module, its own state. The
# roles come from bootstrap/ and the live gateway from infra/, both applied by the owner; this root
# reads the gateway URL from SSM and builds role and bucket names from the account.

data "aws_caller_identity" "current" {}

data "aws_ssm_parameter" "gateway_url" {
  name = var.gateway_url_parameter
}

data "aws_ssm_parameter" "cases_gateway_url" {
  name = var.cases_gateway_url_parameter
}

locals {
  account_id = data.aws_caller_identity.current.account_id

  tags = {
    Project   = var.project_tag
    Repo      = "project47"
    ManagedBy = "infra-agent"
  }

  # The released zip: what tools/release_pr.py wrote after the owner approved `publish` (decision P4).
  release = jsondecode(file(var.release_file))

  artifacts_bucket = "rl-artifacts-${local.account_id}-${var.region}"
  role_arn         = "arn:aws:iam::${local.account_id}:role/rl/rl-agent"
}

# The service created the DEFAULT endpoint's log group together with the runtime (see the module's
# observability.tf); this takes it over. The ID is that of the runtime created on 2026-12-21. Once the
# group is in state the block does nothing. Before an apply that makes a new runtime (after a destroy,
# or a change of the name), remove the block, and expect the create of this group to fail because the
# service has made it already: import it again with the new runtime ID.
import {
  to = module.agent_runtime.aws_cloudwatch_log_group.default_endpoint
  id = "/aws/bedrock-agentcore/runtimes/rl_agent-JwXDrG2BM9-DEFAULT"
}

module "agent_runtime" {
  source = "../infra/modules/agent-runtime"

  name             = var.agent_runtime_name
  role_arn         = local.role_arn
  platform_version = var.platform_version
  live_version     = var.live_version

  artifact = {
    bucket        = local.artifacts_bucket
    key           = local.release.s3_key
    version_id    = local.release.s3_version_id
    sha256_base64 = local.release.zip_sha256_base64
  }

  environment = {
    gateway_url       = nonsensitive(data.aws_ssm_parameter.gateway_url.value)       # a URL, not a secret
    cases_gateway_url = nonsensitive(data.aws_ssm_parameter.cases_gateway_url.value) # selfcheck only
    model_id          = local.release.model_id
    region            = var.region
    release           = local.release.version
    prompt_hash       = local.release.prompt_hash
  }

  tags = local.tags
}
