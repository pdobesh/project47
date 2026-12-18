# The kill switch and the evidence document stand-in (live.tf, Phase B2), with a mocked provider: no
# AWS credentials, no network calls to AWS. CI runs it on every pull request that touches infra/.
#
# The names are checked against rl-tool-live's golden role policy in bootstrap/, which is rendered
# for the same account 111122223333: the switch it may read and the document it may send.
# gateway/tests/test_evidence_document.py checks the document's script and its rules against the
# function's own input rules.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "111122223333"
      arn        = "arn:aws:iam::111122223333:user/reader"
      user_id    = "reader"
    }
  }
}

variables {
  cases_package = "tests/fixtures/package.placeholder"
  live_package  = "tests/fixtures/package.placeholder"
}

run "kill_switch_is_on_and_only_true_or_false" {
  command = plan

  assert {
    condition = (
      aws_ssm_parameter.kill_switch.name == "/rl/agent/enabled"
      && aws_ssm_parameter.kill_switch.type == "String"
      && aws_ssm_parameter.kill_switch.insecure_value == "true"
      && aws_ssm_parameter.kill_switch.allowed_pattern == "^(true|false)$"
    )
    error_message = "The kill switch is the String parameter /rl/agent/enabled, created as true, and SSM accepts only true or false (decision K1)."
  }

  assert {
    condition     = aws_ssm_parameter.kill_switch.tags == tomap({ Project = "aws-reliability-lab", Repo = "project47", ManagedBy = "terraform-infra" })
    error_message = "The kill switch carries the three tags of the lab."
  }
}

# The live gateway's URL is computed by AWS, so the plan is given one (decision D7, Brief 7).
run "gateway_url_parameter_publishes_the_live_gateway_endpoint" {
  command = plan

  override_resource {
    target          = module.live_gateway.aws_bedrockagentcore_gateway.this
    override_during = plan
    values = {
      gateway_arn = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-live-klmnopqrst"
      gateway_url = "https://rl-tools-live-klmnopqrst.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
    }
  }

  assert {
    condition = (
      aws_ssm_parameter.gateway_url.name == "/rl/agent/gateway-url"
      && aws_ssm_parameter.gateway_url.type == "String"
      && aws_ssm_parameter.gateway_url.insecure_value == "https://rl-tools-live-klmnopqrst.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
    )
    error_message = "/rl/agent/gateway-url is a String parameter holding the live gateway's URL, not the cases gateway's."
  }

  assert {
    condition     = aws_ssm_parameter.gateway_url.tags == tomap({ Project = "aws-reliability-lab", Repo = "project47", ManagedBy = "terraform-infra" })
    error_message = "The gateway URL parameter carries the three tags of the lab."
  }

  assert {
    condition = contains(flatten([
      for s in jsondecode(file("../bootstrap/tests/golden/rl-apply.json")).inline_policies["rl-apply"].Statement :
      flatten([s.Resource]) if contains(flatten([s.Action]), "ssm:PutParameter")
    ]), "arn:aws:ssm:eu-north-1:111122223333:parameter${aws_ssm_parameter.gateway_url.name}")
    error_message = "rl-apply may manage exactly this parameter."
  }

  assert {
    condition = contains(flatten([
      for s in jsondecode(file("../bootstrap/tests/golden/rl-plan.json")).inline_policies["rl-plan"].Statement :
      flatten([s.Resource]) if contains(flatten([s.Action]), "ssm:GetParameter")
    ]), "arn:aws:ssm:eu-north-1:111122223333:parameter${aws_ssm_parameter.gateway_url.name}")
    error_message = "rl-plan may read exactly this parameter."
  }
}

# The cases gateway's URL is for selfcheck rows 17 and 18 only (decision A8).
run "cases_gateway_url_parameter_publishes_the_cases_gateway_endpoint" {
  command = plan

  override_resource {
    target          = module.cases_gateway.aws_bedrockagentcore_gateway.this
    override_during = plan
    values = {
      gateway_arn = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-cases-abcdefghij"
      gateway_url = "https://rl-tools-cases-abcdefghij.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
    }
  }

  assert {
    condition = (
      aws_ssm_parameter.cases_gateway_url.name == "/rl/agent/cases-gateway-url"
      && aws_ssm_parameter.cases_gateway_url.type == "String"
      && aws_ssm_parameter.cases_gateway_url.insecure_value == "https://rl-tools-cases-abcdefghij.gateway.bedrock-agentcore.eu-north-1.amazonaws.com/mcp"
      && aws_ssm_parameter.cases_gateway_url.tags == tomap({ Project = "aws-reliability-lab", Repo = "project47", ManagedBy = "terraform-infra" })
    )
    error_message = "/rl/agent/cases-gateway-url is a String parameter holding the cases gateway's URL, with the three tags of the lab."
  }

  assert {
    condition = contains(flatten([
      for s in jsondecode(file("../bootstrap/tests/golden/rl-apply.json")).inline_policies["rl-apply"].Statement :
      flatten([s.Resource]) if contains(flatten([s.Action]), "ssm:PutParameter")
    ]), "arn:aws:ssm:eu-north-1:111122223333:parameter${aws_ssm_parameter.cases_gateway_url.name}")
    error_message = "rl-apply may manage exactly this parameter."
  }

  assert {
    condition = contains(flatten([
      for s in jsondecode(file("../bootstrap/tests/golden/rl-plan.json")).inline_policies["rl-plan"].Statement :
      flatten([s.Resource]) if contains(flatten([s.Action]), "ssm:GetParameter")
    ]), "arn:aws:ssm:eu-north-1:111122223333:parameter${aws_ssm_parameter.cases_gateway_url.name}")
    error_message = "rl-plan may read exactly this parameter."
  }
}

run "evidence_document_is_a_linux_command_with_checked_parameters" {
  command = plan

  assert {
    condition = (
      aws_ssm_document.evidence.name == "rl-evidence"
      && aws_ssm_document.evidence.document_type == "Command"
      && aws_ssm_document.evidence.document_format == "YAML"
      && aws_ssm_document.evidence.target_type == "/AWS::EC2::Instance"
      && aws_ssm_document.evidence.content == file("documents/rl-evidence.yaml")
    )
    error_message = "rl-evidence is a YAML Command document for EC2 instances, with the content of documents/rl-evidence.yaml (decision X1)."
  }

  assert {
    condition = (
      yamldecode(aws_ssm_document.evidence.content).schemaVersion == "2.2"
      && yamldecode(aws_ssm_document.evidence.content).parameters.profile.allowedValues == ["node_disk", "node_kernel", "k8s_workload", "k8s_release", "backup_status"]
      && yamldecode(aws_ssm_document.evidence.content).parameters.pod.allowedPattern == "^([a-z0-9-]{1,63})?$"
      && length(yamldecode(aws_ssm_document.evidence.content).mainSteps) == 1
    )
    error_message = "The document takes profile from the five profiles and pod by pattern, in one step."
  }

  assert {
    condition     = aws_ssm_document.evidence.tags == tomap({ Project = "aws-reliability-lab", Repo = "project47", ManagedBy = "terraform-infra" })
    error_message = "The document carries the three tags of the lab."
  }
}

run "names_match_what_rl_tool_live_may_use" {
  command = plan

  assert {
    condition = contains(flatten([
      for s in jsondecode(file("../bootstrap/tests/golden/rl-tool-live.json")).inline_policies["rl-tool-live"].Statement :
      flatten([s.Resource]) if contains(flatten([s.Action]), "ssm:GetParameter")
    ]), "arn:aws:ssm:eu-north-1:111122223333:parameter${aws_ssm_parameter.kill_switch.name}")
    error_message = "rl-tool-live may read exactly this parameter."
  }

  assert {
    condition = contains(flatten([
      for s in jsondecode(file("../bootstrap/tests/golden/rl-tool-live.json")).inline_policies["rl-tool-live"].Statement :
      flatten([s.Resource]) if contains(flatten([s.Action]), "ssm:SendCommand")
    ]), "arn:aws:ssm:eu-north-1:111122223333:document/${aws_ssm_document.evidence.name}")
    error_message = "rl-tool-live may send exactly this document."
  }
}
