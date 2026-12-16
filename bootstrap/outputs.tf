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
