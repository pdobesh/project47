output "evidence_bucket" {
  description = "Name of the evidence bucket (tools/upload_evidence.py derives the same name)."
  value       = aws_s3_bucket.this["rl-evidence"].bucket
}

output "artifacts_bucket" {
  description = "Name of the artifacts bucket."
  value       = aws_s3_bucket.this["rl-artifacts"].bucket
}

output "cases_gateway" {
  description = "IDs and MCP endpoint of the cases gateway (agent/mcp_client.py, Phase A6)."
  value = {
    gateway_id   = module.cases_gateway.gateway_id
    gateway_arn  = module.cases_gateway.gateway_arn
    gateway_url  = module.cases_gateway.gateway_url
    target_id    = module.cases_gateway.target_id
    function_arn = module.cases_gateway.function_arn
  }
}

output "live_gateway" {
  description = "IDs and MCP endpoint of the live gateway (Session B)."
  value = {
    gateway_id   = module.live_gateway.gateway_id
    gateway_arn  = module.live_gateway.gateway_arn
    gateway_url  = module.live_gateway.gateway_url
    target_id    = module.live_gateway.target_id
    function_arn = module.live_gateway.function_arn
  }
}

output "policy_engine" {
  description = "ID and ARN of the policy engine rl_tools, and the IDs of its policies."
  value = {
    policy_engine_id  = aws_bedrockagentcore_policy_engine.tools.policy_engine_id
    policy_engine_arn = aws_bedrockagentcore_policy_engine.tools.policy_engine_arn
    policy_ids        = { for name, policy in aws_bedrockagentcore_policy.tools : name => policy.policy_id }
  }
}

# Settings of every gateway from configuration only; tests/tool_gateway.tftest.hcl checks them.
output "gateway_settings" {
  description = "Gateway, target, function and log group settings per gateway."
  value = {
    cases = module.cases_gateway.settings
    live  = module.live_gateway.settings
  }
}

# The deliveries of each gateway from configuration only; tests/deliveries.tftest.hcl checks them.
output "gateway_deliveries" {
  description = "Log group, delivery sources, destinations and deliveries per gateway, or null when off."
  value = {
    cases = module.cases_gateway.deliveries
    live  = module.live_gateway.deliveries
  }
}

# Everything that decides what a policy allows: tests/policies.tftest.hcl compares each statement
# with gateway/tests/rendered/<name>.cedar.
output "policy_documents" {
  description = "Name, description, validation mode and Cedar statement of every policy, and the engine."
  value = {
    engine = {
      name = aws_bedrockagentcore_policy_engine.tools.name
      tags = aws_bedrockagentcore_policy_engine.tools.tags
    }
    policies = {
      for name, policy in aws_bedrockagentcore_policy.tools : name => {
        name            = policy.name
        description     = policy.description
        validation_mode = policy.validation_mode
        statements      = [for d in policy.definition : [for c in d.cedar : c.statement]]
      }
    }
  }
}

# Everything that decides who can reach a bucket and how its objects are kept, in one value per
# bucket. tests/buckets.tftest.hcl compares it with tests/golden/<bucket prefix>.json (rendered for
# account 111122223333); tools/update_golden.py --module infra rewrites those files.
output "bucket_documents" {
  description = "Name, policy, public access block, encryption, ownership and versioning of every bucket."
  value = {
    for key, _ in local.buckets : key => {
      bucket        = aws_s3_bucket.this[key].bucket
      force_destroy = aws_s3_bucket.this[key].force_destroy
      policy        = jsondecode(aws_s3_bucket_policy.this[key].policy)
      public_access_block = {
        block_public_acls       = aws_s3_bucket_public_access_block.this[key].block_public_acls
        block_public_policy     = aws_s3_bucket_public_access_block.this[key].block_public_policy
        ignore_public_acls      = aws_s3_bucket_public_access_block.this[key].ignore_public_acls
        restrict_public_buckets = aws_s3_bucket_public_access_block.this[key].restrict_public_buckets
      }
      object_ownership = aws_s3_bucket_ownership_controls.this[key].rule[0].object_ownership
      sse_algorithms = [
        for rule in aws_s3_bucket_server_side_encryption_configuration.this[key].rule :
        rule.apply_server_side_encryption_by_default[0].sse_algorithm
      ]
      versioning = contains(keys(aws_s3_bucket_versioning.this), key) ? aws_s3_bucket_versioning.this[key].versioning_configuration[0].status : "never enabled"
    }
  }
}
