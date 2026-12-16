output "role_arns" {
  description = "ARN of every role in this module."
  value       = { for name, role in aws_iam_role.this : name => role.arn }
}

output "aws_config_snippet" {
  description = "Add these blocks to ~/.aws/config (owner): terraform output -raw aws_config_snippet"
  value = join("\n\n", [
    for name, source in {
      "rl-plan"   = var.reader_source_profile
      "rl-triage" = var.reader_source_profile
      "rl-apply"  = var.apply_source_profile
    } :
    join("\n", compact([
      "[profile ${name}]",
      "role_arn = ${aws_iam_role.this[name].arn}",
      "source_profile = ${source}",
      "region = ${var.region}",
      "output = json",
      var.aws_config_ca_bundle == "" ? "" : "ca_bundle = ${var.aws_config_ca_bundle}",
    ]))
  ])
}

# Everything that decides what a role may do, in one value per role. tests/roles.tftest.hcl compares
# it with tests/golden/<role>.json (rendered for account 111122223333).
output "role_documents" {
  description = "Path, session length, trust policy and policies of every role."
  value = {
    for name, role in aws_iam_role.this : name => {
      path                 = role.path
      max_session_duration = role.max_session_duration
      trust_policy         = jsondecode(role.assume_role_policy)
      inline_policies      = { (aws_iam_role_policy.this[name].name) = jsondecode(aws_iam_role_policy.this[name].policy) }
      exclusive_inline     = aws_iam_role_policies_exclusive.this[name].policy_names
      managed_policy_arns  = aws_iam_role_policy_attachments_exclusive.this[name].policy_arns
    }
  }
}

# The account-wide observability settings of observability.tf, in one value.
# tests/observability.tftest.hcl compares each policy with tests/golden/resource-policies/<name>.json.
output "observability_documents" {
  description = "Resource policies (by name, with the service that stores them) and the Transaction Search settings."
  value = {
    resource_policies = merge(
      { for name, p in aws_cloudwatch_log_resource_policy.this : name => { service = "logs", policy = jsondecode(p.policy_document) } },
      { for name, p in aws_xray_resource_policy.this : name => { service = "xray", policy = jsondecode(p.policy_document) } },
    )
    trace_segment_destination = aws_xray_trace_segment_destination.this.destination
    indexing_rule = {
      name                        = aws_xray_indexing_rule.default.name
      desired_sampling_percentage = aws_xray_indexing_rule.default.rule[0].probabilistic[0].desired_sampling_percentage
    }
  }
}
