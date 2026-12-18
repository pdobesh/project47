# The agent-runtime module on its own: what it refuses (PLAN.md, decisions T2, T4, T5). The happy path is
# tested through the root, infra-agent/tests/agent.tftest.hcl. CI runs it from this folder (terraform.yml,
# job check, matrix entry infra/modules/agent-runtime).

mock_provider "aws" {
  mock_data "aws_s3_object" {
    defaults = {
      checksum_sha256 = "0YRxC0tVANOAc+p+MlUEdGF8CH+DaLcGaF0xP5Gc1GQ="
    }
  }

  mock_resource "aws_bedrockagentcore_agent_runtime" {
    override_during = plan
    defaults = {
      agent_runtime_id      = "rl_agent-a1b2c3d4e5"
      agent_runtime_arn     = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:runtime/rl_agent-a1b2c3d4e5"
      agent_runtime_version = "3"
    }
  }

  mock_resource "aws_bedrockagentcore_agent_runtime_endpoint" {
    override_during = plan
    defaults = {
      agent_runtime_endpoint_arn = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:runtime/rl_agent-a1b2c3d4e5/runtime-endpoint/live"
    }
  }
}

variables {
  name             = "rl_agent"
  role_arn         = "arn:aws:iam::111122223333:role/rl/rl-agent"
  platform_version = "V1"
  live_version     = "2"
  artifact = {
    bucket        = "rl-artifacts-111122223333-eu-north-1"
    key           = "agent/agent.zip"
    version_id    = "fixtureVersionId0000000000000001"
    sha256_base64 = "0YRxC0tVANOAc+p+MlUEdGF8CH+DaLcGaF0xP5Gc1GQ="
  }
  environment = {
    gateway_url       = "https://rl-tools-live-a1b2c3d4e5.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
    cases_gateway_url = "https://rl-tools-cases-f6e5d4c3b2.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
    model_id          = "amazon.nova-lite-v1:0"
    region            = "eu-north-1"
    release           = "1.0.0+abc1234"
    prompt_hash       = "194713ad972b9125a463802fa203cc68e814e7b681bece09a1975df5efd0fa11"
  }
  tags = {
    Project   = "aws-reliability-lab"
    Repo      = "project47"
    ManagedBy = "infra-agent"
  }
}

run "the_fixture_inputs_are_accepted" {
  command = plan
}

run "platform_version_is_v1_or_v2" {
  command = plan

  variables {
    platform_version = "V3"
  }

  expect_failures = [var.platform_version]
}

run "platform_version_has_no_default" {
  command = plan

  variables {
    platform_version = null
  }

  expect_failures = [var.platform_version]
}

run "live_version_is_a_number_not_latest" {
  command = plan

  variables {
    live_version = "latest"
  }

  expect_failures = [var.live_version]
}

run "the_cases_gateway_is_not_the_live_gateway" {
  command = plan

  variables {
    environment = {
      gateway_url       = "https://rl-tools-cases-a1b2c3d4e5.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
      cases_gateway_url = "https://rl-tools-cases-f6e5d4c3b2.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
      model_id          = "amazon.nova-lite-v1:0"
      region            = "eu-north-1"
      release           = "1.0.0+abc1234"
      prompt_hash       = "194713ad972b9125a463802fa203cc68e814e7b681bece09a1975df5efd0fa11"
    }
  }

  expect_failures = [var.environment]
}

run "the_live_gateway_is_not_the_cases_gateway" {
  command = plan

  variables {
    environment = {
      gateway_url       = "https://rl-tools-live-a1b2c3d4e5.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
      cases_gateway_url = "https://rl-tools-live-a1b2c3d4e5.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
      model_id          = "amazon.nova-lite-v1:0"
      region            = "eu-north-1"
      release           = "1.0.0+abc1234"
      prompt_hash       = "194713ad972b9125a463802fa203cc68e814e7b681bece09a1975df5efd0fa11"
    }
  }

  expect_failures = [var.environment]
}

run "another_role_is_refused" {
  command = plan

  variables {
    role_arn = "arn:aws:iam::111122223333:role/rl/rl-apply"
  }

  expect_failures = [var.role_arn]
}

run "a_zip_key_outside_agent_is_refused" {
  command = plan

  variables {
    artifact = {
      bucket        = "rl-artifacts-111122223333-eu-north-1"
      key           = "evidence/agent.zip"
      version_id    = "fixtureVersionId0000000000000001"
      sha256_base64 = "0YRxC0tVANOAc+p+MlUEdGF8CH+DaLcGaF0xP5Gc1GQ="
    }
  }

  expect_failures = [var.artifact]
}

run "a_zip_with_another_checksum_is_refused" {
  command = plan

  override_data {
    target = data.aws_s3_object.zip
    values = {
      checksum_sha256 = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
    }
  }

  expect_failures = [data.aws_s3_object.zip]
}
