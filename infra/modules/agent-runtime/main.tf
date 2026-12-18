# The agent on AgentCore Runtime (PLAN.md, decisions T2 to T5): a code runtime from the released zip, no
# authorizer block (inbound authentication is IAM SigV4), and the endpoint live pinned to a committed
# version. Written and tested in Session A, applied only by the pipeline of Session B.

locals {
  # Starts from the root of the zip (tools/package_agent.py), with the OpenTelemetry wrapper (decision O1).
  entry_point = ["opentelemetry-instrument", "runtime_app.py"]

  environment_variables = {
    RL_GATEWAY_URL = var.environment.gateway_url
    # Read by the selfcheck mode only (decision A8): rows 17 and 18 call the cases gateway as rl-agent.
    RL_CASES_GATEWAY_URL = var.environment.cases_gateway_url
    RL_MODEL_ID          = var.environment.model_id
    RL_REGION            = var.environment.region
    RL_RELEASE           = var.environment.release
    RL_PROMPT_HASH       = var.environment.prompt_hash
    # Spans go to aws/spans, where Brief 6 already reads the gateway spans (decision O1).
    UNIFIED_TRACES_DESTINATION_ENABLED = "false"
  }
}

# The apply fails when the object under the version ID is not the released zip (decision T4).
data "aws_s3_object" "zip" {
  bucket        = var.artifact.bucket
  key           = var.artifact.key
  version_id    = var.artifact.version_id
  checksum_mode = "ENABLED"

  lifecycle {
    postcondition {
      condition     = self.checksum_sha256 == var.artifact.sha256_base64
      error_message = "The zip under this S3 version ID has another SHA-256 than agent/release.json says."
    }
  }
}

resource "aws_bedrockagentcore_agent_runtime" "this" {
  agent_runtime_name = var.name
  description        = "Live triage agent (project47, Brief 7). Reads evidence through the live gateway and proposes; never writes."
  role_arn           = var.role_arn
  platform_version   = var.platform_version

  agent_runtime_artifact {
    code_configuration {
      entry_point = local.entry_point
      runtime     = "PYTHON_3_13"

      code {
        s3 {
          bucket     = var.artifact.bucket
          prefix     = var.artifact.key
          version_id = var.artifact.version_id
        }
      }
    }
  }

  network_configuration {
    network_mode = "PUBLIC"
  }

  # No authorizer_configuration: inbound authentication is IAM SigV4 (decision T2).

  lifecycle_configuration = [{
    idle_runtime_session_timeout = 300
    max_lifetime                 = 900
  }]

  environment_variables = local.environment_variables
  tags                  = var.tags

  # The artifact is read at the version ID, and the check above decides whether it is the released one.
  depends_on = [data.aws_s3_object.zip]
}

# Pinned to a committed version, never wired to the runtime's computed version (decision T5). A change of
# the runtime makes a new version and needs a pull request that raises live_version.
resource "aws_bedrockagentcore_agent_runtime_endpoint" "live" {
  name                  = "live"
  description           = "Version ${var.live_version} of ${var.name}; raised by a pull request, lowered to roll back."
  agent_runtime_id      = aws_bedrockagentcore_agent_runtime.this.agent_runtime_id
  agent_runtime_version = var.live_version
  tags                  = var.tags
}
