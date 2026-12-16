# Every IAM role of Brief 6, applied by the owner as the admin identity (PLAN.md, decision I1).
#
# One rule per role: exactly one inline policy, named like the role, rendered from
# policies/<role>.json.tftpl; no managed policy; the exclusive resources remove anything added
# outside Terraform. tests/roles.tftest.hcl compares every rendered role with
# tests/golden/<role>.json and checks the wildcard rules.
#
# Templates take only the scalar placeholders in local.template_vars, written as ${name}. The
# account ID comes from the caller identity, so no account ID is in Git.

data "aws_caller_identity" "current" {}

locals {
  partition  = "aws"
  account_id = data.aws_caller_identity.current.account_id

  template_vars = {
    partition       = local.partition
    region          = var.region
    account_id      = local.account_id
    model_id        = var.model_id
    project_tag     = var.project_tag
    state_bucket    = var.state_bucket != "" ? var.state_bucket : "tfstate-${local.account_id}-${var.region}"
    state_prefix    = "project46"
    evidence_bucket = "rl-evidence-${local.account_id}-${var.region}"
  }

  # --- trust policies -------------------------------------------------------------------------

  trust_readers = {
    Version = "2012-10-17"
    Statement = [{
      Sid       = "OwnerReadOnlyIdentities"
      Effect    = "Allow"
      Principal = { AWS = var.reader_principal_arns }
      Action    = "sts:AssumeRole"
    }]
  }

  trust_admins = {
    Version = "2012-10-17"
    Statement = [{
      Sid       = "OwnerAdminIdentities"
      Effect    = "Allow"
      Principal = { AWS = var.apply_principal_arns }
      Action    = "sts:AssumeRole"
    }]
  }

  trust_lambda = {
    Version = "2012-10-17"
    Statement = [{
      Sid       = "LambdaService"
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  }

  # As in the AgentCore Gateway documentation: the service may assume the role only for a gateway
  # of this account whose ID starts with the gateway's name (IDs are <name>-<suffix>).
  trust_gateway = {
    for gateway in ["rl-tools-cases"] : gateway => {
      Version = "2012-10-17"
      Statement = [{
        Sid       = "AgentCoreGateway"
        Effect    = "Allow"
        Principal = { Service = "bedrock-agentcore.amazonaws.com" }
        Action    = "sts:AssumeRole"
        Condition = {
          StringEquals = { "aws:SourceAccount" = local.account_id }
          ArnLike = {
            "aws:SourceArn" = "arn:${local.partition}:bedrock-agentcore:${var.region}:${local.account_id}:gateway/${gateway}-*"
          }
        }
      }]
    }
  }

  # --- the roles --------------------------------------------------------------------------------

  roles = {
    "rl-plan" = {
      path        = "/"
      description = "Brief 6: read what bootstrap/ and infra/ manage, for terraform plan. No writes."
      trust       = local.trust_readers
    }
    "rl-apply" = {
      path        = "/"
      description = "Brief 6: apply infra/ (buckets, Lambda, AgentCore gateways and policies). No IAM writes."
      trust       = local.trust_admins
    }
    "rl-triage" = {
      path        = "/"
      description = "Evaluation identity: one model, and the cases gateway only."
      trust       = local.trust_readers
    }
    "rl-tool-cases" = {
      path        = "/rl/"
      description = "Lambda rl-tool-cases: read recorded evidence under cases/ in the evidence bucket."
      trust       = local.trust_lambda
    }
    "rl-gateway-cases" = {
      path        = "/rl/"
      description = "Gateway rl-tools-cases: invoke rl-tool-cases and ask the policy engine."
      trust       = local.trust_gateway["rl-tools-cases"]
    }
  }
}

resource "aws_iam_role" "this" {
  for_each = local.roles

  name                 = each.key
  path                 = each.value.path
  description          = each.value.description
  max_session_duration = 3600
  assume_role_policy   = jsonencode(each.value.trust)
}

# jsondecode checks that the rendered template is valid JSON; jsonencode stores it minified, which
# keeps rl-apply well inside the 10,240-character limit for inline policies.
resource "aws_iam_role_policy" "this" {
  for_each = local.roles

  name   = each.key
  role   = aws_iam_role.this[each.key].name
  policy = jsonencode(jsondecode(templatefile("${path.module}/policies/${each.key}.json.tftpl", local.template_vars)))
}

resource "aws_iam_role_policies_exclusive" "this" {
  for_each = local.roles

  role_name    = aws_iam_role.this[each.key].name
  policy_names = [aws_iam_role_policy.this[each.key].name]
}

resource "aws_iam_role_policy_attachments_exclusive" "this" {
  for_each = local.roles

  role_name   = aws_iam_role.this[each.key].name
  policy_arns = []
}
