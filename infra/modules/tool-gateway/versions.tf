terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
      # The AgentCore gateway resources need 6.75.0 (PLAN.md, section 0); the root module pins the same.
      version = ">= 6.75.0, < 7.0.0"
    }
  }
}
