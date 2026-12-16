# The policy engine and its four Cedar policies (PLAN.md, Phase B3, decisions C1 to C5).
#
# One engine, rl_tools, serves both gateways; each gateway sets its own mode (gateways.tf). Default
# deny: a call is allowed only when a permit matches it, so a gateway in ENFORCE without matching
# policies denies everything. Each permit names one tool on one gateway, the roles that may call it,
# and the tests on its input (decision C3). The templates are gateway/policies/<name>.cedar.tftpl,
# with the placeholders account_id and gateway_arn only (decision C2); gateway/policies/render.py
# renders the same files for the offline tests, and gateway/tests/rendered/ holds both renders for
# account 111122223333.
#
# Policies take no tags, the one exception to the tagging rule, with gateway targets.

locals {
  # Key: the policy name, which also names its template and its golden render.
  policies = {
    cases_get_evidence = { gateway = "cases", description = "rl-triage and rl-agent read recorded evidence: source case:c*, one of the five profiles." }
    cases_get_runbook  = { gateway = "cases", description = "rl-triage and rl-agent read a runbook on the cases gateway: source case:c*." }
    live_get_evidence  = { gateway = "live", description = "rl-agent reads live evidence: source live, one of the five profiles." }
    live_get_runbook   = { gateway = "live", description = "rl-agent reads a runbook on the live gateway: source live." }
  }

  gateway_arns = {
    cases = module.cases_gateway.gateway_arn
    live  = module.live_gateway.gateway_arn
  }

  policy_statements = {
    for name, policy in local.policies : name => templatefile("${path.module}/../gateway/policies/${name}.cedar.tftpl", {
      account_id  = local.account_id
      gateway_arn = local.gateway_arns[policy.gateway]
    })
  }
}

resource "aws_bedrockagentcore_policy_engine" "tools" {
  name        = "rl_tools"
  description = "Cedar policies of the lab's tool gateways rl-tools-cases and rl-tools-live (project46, Brief 6)."
  tags        = local.tags
}

resource "aws_bedrockagentcore_policy" "tools" {
  for_each = local.policies

  name             = each.key
  description      = each.value.description
  policy_engine_id = aws_bedrockagentcore_policy_engine.tools.policy_engine_id
  # The service's own default, set here so that it stays: the Cedar analyzer refuses a policy that
  # allows everything, allows nothing, or reads an argument the tool does not have.
  validation_mode = "FAIL_ON_ANY_FINDINGS"

  definition {
    cedar {
      statement = local.policy_statements[each.key]
    }
  }

  # The analyzer checks a policy against the tools of the gateways the engine is attached to, so
  # both gateways and their targets come first.
  depends_on = [module.cases_gateway, module.live_gateway]
}
