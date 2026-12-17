terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
      # aws_bedrockagentcore_agent_runtime with code_configuration and platform_version (PLAN.md, section 0).
      version = ">= 6.75.0, < 7.0.0"
    }
  }
}
