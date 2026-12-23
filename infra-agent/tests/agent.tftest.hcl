# Runs with a mocked provider: no AWS credentials, no network calls to AWS. CI runs it on every pull
# request that touches infra-agent/, infra/modules/agent-runtime/ or agent/release.json.
#
# Checks the decisions T2 to T5 and O3 of PLAN.md from configuration, and the patterns that bootstrap/
# grants (runtime/rl_agent-*, log group runtimes/rl_agent-*, alarm rl_agent-*).

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "111122223333"
      arn        = "arn:aws:iam::111122223333:user/reader"
      user_id    = "reader"
    }
  }

  # The URL of the live gateway as infra/ publishes it (Session B). The ID suffix is made up.
  mock_data "aws_ssm_parameter" {
    defaults = {
      value = "https://rl-tools-live-a1b2c3d4e5.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
    }
  }

  # What S3 reports for the object under the version ID: the checksum of tests/fixtures/release.json.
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

# The other parameter holds the cases gateway's URL (read by selfcheck only, decision A8).
override_data {
  target = data.aws_ssm_parameter.cases_gateway_url
  values = {
    value = "https://rl-tools-cases-f6e5d4c3b2.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
  }
}

# The DEFAULT endpoint's log group comes in through an import block, which a mock provider cannot serve.
override_resource {
  target          = module.agent_runtime.aws_cloudwatch_log_group.default_endpoint
  override_during = plan
  values = {
    arn = "arn:aws:logs:eu-north-1:111122223333:log-group:/aws/bedrock-agentcore/runtimes/rl_agent-a1b2c3d4e5-DEFAULT"
  }
}

variables {
  release_file     = "tests/fixtures/release.json"
  platform_version = "V1"
  live_version     = "2"
}

run "runtime_follows_the_decisions" {
  command = plan

  assert {
    condition     = output.settings.name == "rl_agent" && output.settings.role_arn == "arn:aws:iam::111122223333:role/rl/rl-agent"
    error_message = "The runtime is rl_agent and runs as role/rl/rl-agent (decision T2)."
  }

  assert {
    condition     = output.settings.runtime == "PYTHON_3_13" && jsonencode(output.settings.entry_point) == jsonencode(["opentelemetry-instrument", "runtime_app.py"])
    error_message = "A Python 3.13 code runtime that starts as opentelemetry-instrument runtime_app.py (decisions A1, O1)."
  }

  assert {
    condition     = output.settings.s3.bucket == "rl-artifacts-111122223333-eu-north-1" && output.settings.s3.prefix == "agent/agent.zip" && output.settings.s3.version_id == "fixtureVersionId0000000000000001"
    error_message = "The artifact is the full S3 key at the version ID of release.json (decisions T2, P4)."
  }

  assert {
    condition     = output.settings.network_mode == "PUBLIC" && output.settings.has_authorizer == false
    error_message = "Public network mode and no authorizer block: inbound authentication is IAM SigV4 (decision T2)."
  }

  assert {
    condition     = jsonencode(output.settings.lifecycle) == jsonencode([{ idle_runtime_session_timeout = 300, max_lifetime = 900 }])
    error_message = "idle_runtime_session_timeout 300 and max_lifetime 900 (decision T3)."
  }

  assert {
    condition = jsonencode(sort(keys(output.settings.environment_variables))) == jsonencode(sort([
      "RL_GATEWAY_URL", "RL_CASES_GATEWAY_URL", "RL_MODEL_ID", "RL_REGION", "RL_RELEASE", "RL_PROMPT_HASH", "UNIFIED_TRACES_DESTINATION_ENABLED",
    ]))
    error_message = "The environment is exactly the seven variables of decisions T2, A8 and O1."
  }

  assert {
    condition = (
      output.settings.environment_variables.RL_MODEL_ID == "amazon.nova-lite-v1:0" &&
      output.settings.environment_variables.RL_REGION == "eu-north-1" &&
      output.settings.environment_variables.RL_RELEASE == "2026.12.17-1" &&
      output.settings.environment_variables.RL_PROMPT_HASH == "194713ad972b9125a463802fa203cc68e814e7b681bece09a1975df5efd0fa11" &&
      output.settings.environment_variables.UNIFIED_TRACES_DESTINATION_ENABLED == "false" &&
      startswith(output.settings.environment_variables.RL_GATEWAY_URL, "https://rl-tools-live-") &&
      startswith(output.settings.environment_variables.RL_CASES_GATEWAY_URL, "https://rl-tools-cases-")
    )
    error_message = "Release data comes from release.json, the gateway URL from the live gateway, the cases URL (selfcheck only) from the cases gateway, and spans go to aws/spans (decision O1)."
  }

  assert {
    condition     = jsonencode(output.settings.tags) == jsonencode({ ManagedBy = "infra-agent", Project = "aws-reliability-lab", Repo = "project47" })
    error_message = "Tags are Project, Repo and ManagedBy = infra-agent (CLAUDE.md)."
  }

  assert {
    condition     = length(regexall("[0-9]{12}", jsonencode(output.settings.environment_variables))) == 0
    error_message = "No account ID goes into the environment of the runtime."
  }
}

run "live_endpoint_is_pinned_to_the_committed_version" {
  command = plan

  # The mocked runtime reports version 3; the endpoint must still serve the committed 2 (decision T5).
  assert {
    condition     = output.settings.endpoint.name == "live" && output.settings.endpoint.version == "2" && output.runtime_version == "3"
    error_message = "live serves var.live_version, never the runtime's computed version."
  }
}

run "observability_follows_the_roles_patterns" {
  command = plan

  assert {
    condition     = output.settings.log_group.name == "/aws/bedrock-agentcore/runtimes/rl_agent-a1b2c3d4e5-live" && output.settings.log_group.retention_in_days == 14
    error_message = "The log group is runtimes/<runtime id>-live with 14 days of retention (decision O3)."
  }

  assert {
    condition     = startswith(output.settings.log_group.name, "/aws/bedrock-agentcore/runtimes/rl_agent-")
    error_message = "rl-apply is granted the log group by this prefix (bootstrap/policies/parts/agent-stack)."
  }

  assert {
    condition = (
      output.settings.default_log_group.name == "/aws/bedrock-agentcore/runtimes/rl_agent-a1b2c3d4e5-DEFAULT" &&
      output.settings.default_log_group.retention_in_days == 14 &&
      jsonencode(output.settings.default_log_group.tags) == jsonencode({ ManagedBy = "infra-agent", Project = "aws-reliability-lab", Repo = "project47" })
    )
    error_message = "The DEFAULT endpoint's log group, which the service creates, is taken over with the live group's retention and tags."
  }

  assert {
    condition = (
      jsonencode(sort(keys(output.settings.metric_filters))) == jsonencode(["escalated", "tokens_total", "tool_errors"]) &&
      alltrue([for f in values(output.settings.metric_filters) : f.namespace == "RL/Agent" && length(coalesce(f.dimension, {})) == 0 && startswith(f.name, "rl_agent-")])
    )
    error_message = "Three metric filters into RL/Agent with no dimensions (decision O3)."
  }

  assert {
    condition = jsonencode({ for key, f in output.settings.metric_filters : key => f.pattern }) == jsonencode({
      escalated    = "{ $.escalated IS TRUE }"
      tokens_total = "{ $.tokens_total = * }"
      tool_errors  = "{ $.tool_errors = * }"
    })
    error_message = "Each filter matches the agent's JSON line: escalated is a boolean there, and `= true` matches only the text."
  }

  assert {
    condition     = output.settings.alarm.name == "rl_agent-tokens-5m" && output.settings.alarm.period == 300 && output.settings.alarm.metric == "tokens_total" && output.settings.alarm.namespace == "RL/Agent"
    error_message = "One alarm on the token sum per five minutes, named by the pattern rl_agent-* (decision O3)."
  }
}
