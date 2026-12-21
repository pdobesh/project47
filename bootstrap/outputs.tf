output "role_arns" {
  description = "ARN of every role in this module."
  value       = { for name, role in aws_iam_role.this : name => role.arn }
}

output "aws_config_snippet" {
  description = "Add these blocks to ~/.aws/config (owner): terraform output -raw aws_config_snippet"
  value = join("\n\n", [
    for name, source in {
      "rl-plan"     = var.reader_source_profile
      "rl-triage"   = var.reader_source_profile
      "rl-apply"    = var.apply_source_profile
      "rl-operator" = var.apply_source_profile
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
      # The documents of the attached managed policies, so that the golden file shows everything the
      # role may do.
      managed_policies = {
        for policy, p in aws_iam_policy.this : policy => jsondecode(p.policy)
        if contains(aws_iam_role_policy_attachments_exclusive.this[name].policy_arns, p.arn)
      }
    }
  }
}

# The managed policies of this module, compared with tests/golden/managed/<name>.json.
output "managed_policy_documents" {
  description = "Path, ARN and document of every customer managed policy in this module."
  value = {
    for name, p in aws_iam_policy.this : name => {
      path   = p.path
      arn    = p.arn
      policy = jsondecode(p.policy)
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

# Policy parts that no role of this module carries yet, as policy documents. None since rl-operator
# carries rl-operator-agent; a part written ahead of its role goes in the list. tests/roles.tftest.hcl
# compares each with tests/golden/parts/<name>.json.
output "unattached_policy_parts" {
  description = "Policy documents of the parts that belong to no role here yet."
  value = {
    for part in [] : part => { Version = "2012-10-17", Statement = local.parts[part] }
  }
}

# The statements of each shared part, so that the tests can check that every role that carries a
# part carries all of it.
output "policy_parts" {
  description = "Statements of every policy part, by part name."
  value       = local.parts
}
