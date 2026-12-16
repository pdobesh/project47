# What the live tool needs besides its gateway (PLAN.md, Phase B2): the kill switch (decision K1) and
# the evidence document stand-in (decision X1). Phase B3 adds the live instance of module
# tool-gateway, whose function reads the switch and sends the document.
#
# rl-apply may manage exactly these two names; rl-tool-live may read the switch and send the document
# to instances tagged Project = aws-reliability-lab (bootstrap/policies/).

# The switch: "true" lets the live tool work, anything else stops it within 10 seconds. The owner
# flips it with tools/kill_switch.py; Terraform sets it once and never resets it, so an apply cannot
# switch a stopped agent back on. allowed_pattern makes SSM refuse any other value.
resource "aws_ssm_parameter" "kill_switch" {
  name            = "/rl/agent/enabled"
  description     = "Kill switch of the live tool (project46, decision K1): true or false."
  type            = "String"
  tier            = "Standard"
  allowed_pattern = "^(true|false)$"
  insecure_value  = "true" # not a secret; shown in plans and tests
  tags            = local.tags

  lifecycle {
    ignore_changes = [insecure_value]
  }
}

resource "aws_ssm_document" "evidence" {
  name            = "rl-evidence"
  document_type   = "Command"
  document_format = "YAML"
  target_type     = "/AWS::EC2::Instance"
  content         = file("${path.module}/documents/rl-evidence.yaml")
  tags            = local.tags
}
