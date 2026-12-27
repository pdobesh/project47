# Every IAM role of Brief 6, applied by the owner as the admin identity (PLAN.md, decision I1).
#
# One rule per role: exactly one inline policy, named like the role, rendered from
# policies/<role>.json.tftpl; no managed policy; the exclusive resources remove anything added
# outside Terraform. tests/roles.tftest.hcl compares every rendered role with
# tests/golden/<role>.json and checks the wildcard rules.
#
# Templates take only the scalar placeholders in local.template_vars, written as ${name}. The
# account ID comes from the caller identity, so no account ID is in Git.
#
# Session B (B1) adds rl-tool-live, rl-gateway-live and rl-agent; observability.tf adds Transaction
# Search and the resource policies that log and trace deliveries need.
#
# Brief 7 (A0) adds the agent runtime to rl-apply, rl-plan and rl-agent, and two GitHub Actions roles
# under /rl/ci/. Statements that two roles must share live once in policies/parts/<part>.json.tftpl:
#   - agent-read (rl-plan and rl-ci-agent-plan) is appended to the role's own inline policy;
#   - agent-stack (rl-apply and rl-ci-agent-deploy) is the one customer managed policy of this module,
#     rl-agent-stack, attached to both. IAM counts all inline policies of a role against one limit of
#     10,240 characters, and rl-apply with the agent statements inline would pass it (PLAN.md, A0).
#   - rl-operator-agent is the whole policy of rl-operator, the owner's identity for calling the agent
#     (PLAN.md, decisions K2 and S2). The role is new here: the operator roles of Briefs 3 and 4
#     (project43-rl-operator, project44-rl-operator) stay with the drills, so D8 creates instead of
#     taking over.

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
    state_prefix    = "project47"
    evidence_bucket = "rl-evidence-${local.account_id}-${var.region}"
    agent_runtime   = var.agent_runtime_name
    # Brief 7's own keys: they do not follow state_prefix, which moved to project47 with the state (PLAN.md D7).
    agent_state      = "project47/infra-agent/terraform.tfstate"
    plans_prefix     = "project47/plans"
    artifacts_bucket = "rl-artifacts-${local.account_id}-${var.region}"
  }

  # Statements that must be identical in several roles.
  parts = {
    for part in ["agent-stack", "agent-read", "rl-operator-agent"] :
    part => jsondecode(templatefile("${path.module}/policies/parts/${part}.json.tftpl", local.template_vars)).Statement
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
    for gateway in ["rl-tools-cases", "rl-tools-live"] : gateway => {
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

  # The execution role of the Brief 7 agent: AgentCore Runtime may assume it only for a runtime of
  # this account named like var.agent_runtime_name (runtime IDs are <name>-<suffix>). The AgentCore
  # documentation's example allows any AgentCore resource of the account (":*"); this is narrower,
  # and Brief 7's first deploy proves it (PLAN.md, B1 progress).
  trust_runtime = {
    Version = "2012-10-17"
    Statement = [{
      Sid       = "AgentCoreRuntime"
      Effect    = "Allow"
      Principal = { Service = "bedrock-agentcore.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = {
        StringEquals = { "aws:SourceAccount" = local.account_id }
        ArnLike = {
          "aws:SourceArn" = "arn:${local.partition}:bedrock-agentcore:${var.region}:${local.account_id}:runtime/${var.agent_runtime_name}-*"
        }
      }
    }]
  }

  # GitHub Actions of this repository through OIDC (PLAN.md decision D1, the pattern of Brief 5b). The
  # provider belongs to projekt41 and is only named here. One statement per subject, StringEquals
  # only. The subject uses the repository's immutable format with numeric owner and repository IDs.
  oidc_host = "token.actions.githubusercontent.com"
  github    = "repo:${var.github_owner}@${var.github_owner_id}/${var.github_repo}@${var.github_repo_id}:"
  workflows = "${var.github_owner}/${var.github_repo}/.github/workflows"
  main_workflows = [
    "${local.workflows}/terraform.yml@refs/heads/main",
    "${local.workflows}/release.yml@refs/heads/main",
  ]
  # Only terraform.yml assumes the plan role; release.yml assumes the deploy role alone.
  plan_workflows = ["${local.workflows}/terraform.yml@refs/heads/main"]

  # A pull request runs the branch's own workflow file, so pinning the file adds nothing there; the
  # statement requires the workflow name instead. On main and in the environment prod only merged
  # files run, so those statements pin the file and the ref.
  github_claims = {
    "rl-ci-agent-plan" = {
      PullRequest = { sub = ["${local.github}pull_request"], workflow = ["terraform"] }
      Main        = { sub = ["${local.github}ref:refs/heads/main"], job_workflow_ref = local.plan_workflows }
    }
    "rl-ci-agent-deploy" = {
      ProdEnvironment = { sub = ["${local.github}environment:prod"], job_workflow_ref = local.main_workflows, ref = ["refs/heads/main"] }
    }
  }

  trust_github = {
    for role, statements in local.github_claims : role => {
      Version = "2012-10-17"
      Statement = [
        for sid, claims in statements : {
          Sid       = sid
          Effect    = "Allow"
          Principal = { Federated = "arn:${local.partition}:iam::${local.account_id}:oidc-provider/${local.oidc_host}" }
          Action    = "sts:AssumeRoleWithWebIdentity"
          Condition = {
            StringEquals = merge(
              { "${local.oidc_host}:aud" = "sts.amazonaws.com" },
              { for claim, values in claims : "${local.oidc_host}:${claim}" => values },
            )
          }
        }
      ]
    }
  }

  # --- the roles --------------------------------------------------------------------------------

  roles = {
    "rl-plan" = {
      path        = "/"
      description = "Brief 6 and 7: read what bootstrap/, infra/ and infra-agent/ manage, for terraform plan. No writes."
      trust       = local.trust_readers
      parts       = ["agent-read"]
    }
    "rl-apply" = {
      path        = "/"
      description = "Brief 6 and 7: apply infra/ and infra-agent/. No IAM writes but PassRole and one service-linked role."
      trust       = local.trust_admins
      managed     = ["rl-agent-stack"]
    }
    "rl-triage" = {
      path        = "/"
      description = "Evaluation identity: one model, and the cases gateway only."
      trust       = local.trust_readers
    }
    # The owner's admin identity only, never the reader that Claude uses: a call spends money and
    # reaches the node through the live gateway (K2).
    "rl-operator" = {
      path        = "/"
      description = "Brief 7 operator: invoke the agent's endpoint live, stop its sessions, set the kill switch. Nothing else."
      trust       = local.trust_admins
      parts       = ["rl-operator-agent"]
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
    "rl-tool-live" = {
      path        = "/rl/"
      description = "Lambda rl-tool-live: read the kill switch, run rl-evidence on lab instances, store results under live/."
      trust       = local.trust_lambda
    }
    "rl-gateway-live" = {
      path        = "/rl/"
      description = "Gateway rl-tools-live: invoke rl-tool-live and ask the policy engine."
      trust       = local.trust_gateway["rl-tools-live"]
    }
    "rl-agent" = {
      path        = "/rl/"
      description = "Brief 7 agent on AgentCore Runtime: one model, both gateways, its code, its own telemetry."
      trust       = local.trust_runtime
    }
    "rl-ci-agent-plan" = {
      path        = "/rl/ci/"
      description = "GitHub Actions (project47): plan infra-agent/, take its state lock, upload plan files."
      trust       = local.trust_github["rl-ci-agent-plan"]
      parts       = ["agent-read"]
    }
    "rl-ci-agent-deploy" = {
      path        = "/rl/ci/"
      description = "GitHub Actions (project47) in environment prod: apply infra-agent/ and upload the agent zip."
      trust       = local.trust_github["rl-ci-agent-deploy"]
      managed     = ["rl-agent-stack"]
    }
  }

  # The one managed policy, and the part it is made of.
  managed_policies = {
    "rl-agent-stack" = {
      description = "Brief 7: deploy the agent runtime, its endpoint, zip, state and telemetry. Attached to rl-apply and rl-ci-agent-deploy."
      part        = "agent-stack"
    }
  }
}

resource "aws_iam_policy" "this" {
  for_each = local.managed_policies

  name        = each.key
  path        = "/rl/"
  description = each.value.description
  policy      = jsonencode({ Version = "2012-10-17", Statement = local.parts[each.value.part] })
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
# keeps rl-apply inside the 10,240-character limit for inline policies. A role's parts come after the
# statements of its own template.
resource "aws_iam_role_policy" "this" {
  for_each = local.roles

  name = each.key
  role = aws_iam_role.this[each.key].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      jsondecode(templatefile("${path.module}/policies/${each.key}.json.tftpl", local.template_vars)).Statement,
      flatten([for part in try(each.value.parts, []) : local.parts[part]]),
    )
  })
}

resource "aws_iam_role_policies_exclusive" "this" {
  for_each = local.roles

  role_name    = aws_iam_role.this[each.key].name
  policy_names = [aws_iam_role_policy.this[each.key].name]
}

resource "aws_iam_role_policy_attachments_exclusive" "this" {
  for_each = local.roles

  role_name   = aws_iam_role.this[each.key].name
  policy_arns = [for name in try(each.value.managed, []) : aws_iam_policy.this[name].arn]
}
