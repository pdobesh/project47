terraform {
  required_version = "~> 1.17"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.75.0, < 7.0.0"
    }
  }

  # State lives in the shared state bucket under project47/infra-agent/, with S3 native locking
  # (decision T1). The bucket name contains the account ID, so it is not written here: locally it comes
  # from the gitignored backend.hcl (copy backend.hcl.example), in CI from the secret ACCOUNT_ID through
  # -backend-config. `init -backend=false` never touches state.
  backend "s3" {}
}

# Credentials come from the environment, never from this file: rl-plan locally (Claude, -lock=false),
# rl-ci-agent-plan and rl-ci-agent-deploy through GitHub OIDC in the pipeline (decisions D1 and D3).
provider "aws" {
  region = var.region
  default_tags {
    tags = local.tags
  }
}
