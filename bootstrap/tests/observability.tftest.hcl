# Transaction Search and the delivery resource policies of observability.tf (Phase B1), with a
# mocked provider: no AWS credentials, no network calls. CI runs it on every PR.
#
#   1. Golden files: every resource policy, rendered for account 111122223333, must equal
#      tests/golden/resource-policies/<name>.json (the service that stores it and the policy).
#      `python tools/update_golden.py` rewrites them after a change.
#   2. Rules: each statement lets one AWS service principal write, only for this account, only from
#      the source the documentation names, and only into the lab's own resources.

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
  reader_principal_arns = ["arn:aws:iam::111122223333:user/reader"]
  apply_principal_arns  = ["arn:aws:iam::111122223333:user/admin"]
}

run "resource_policies_equal_their_golden_files" {
  command = plan

  assert {
    condition = toset(keys(output.observability_documents.resource_policies)) == toset([
      for f in fileset("tests/golden/resource-policies", "*.json") : trimsuffix(f, ".json")
    ])
    error_message = "Every resource policy needs tests/golden/resource-policies/<name>.json, and every such file needs a policy."
  }

  assert {
    condition = alltrue([
      for name, doc in output.observability_documents.resource_policies :
      fileexists("tests/golden/resource-policies/${name}.json") && jsonencode(doc) == jsonencode(jsondecode(file("tests/golden/resource-policies/${name}.json")))
    ])
    error_message = "Rendered resource policies differ from their golden files: ${join(", ", [for name, doc in output.observability_documents.resource_policies : name if !fileexists("tests/golden/resource-policies/${name}.json") || jsonencode(doc) != jsonencode(try(jsondecode(file("tests/golden/resource-policies/${name}.json")), null))])}. Rendered resource policies: ${jsonencode({ for name, doc in output.observability_documents.resource_policies : name => doc if !fileexists("tests/golden/resource-policies/${name}.json") || jsonencode(doc) != jsonencode(try(jsondecode(file("tests/golden/resource-policies/${name}.json")), null)) })}"
  }
}

run "resource_policies_follow_the_rules" {
  command = plan

  assert {
    condition = alltrue(flatten([
      for name, doc in output.observability_documents.resource_policies : [
        for s in doc.policy.Statement :
        s.Effect == "Allow"
        && length(setsubtract(keys(s), ["Sid", "Effect", "Principal", "Action", "Resource", "Condition"])) == 0
        && jsonencode(keys(s.Principal)) == jsonencode(["Service"])
        && contains(["xray.amazonaws.com", "delivery.logs.amazonaws.com"], s.Principal.Service)
      ]
    ]))
    error_message = "Resource policy statements are Allow, for one service principal (X-Ray or log delivery), without NotAction, NotResource or NotPrincipal."
  }

  assert {
    condition = alltrue(flatten([
      for name, doc in output.observability_documents.resource_policies : [
        for s in doc.policy.Statement : [for a in flatten([s.Action]) : !strcontains(a, "*")]
      ]
    ]))
    error_message = "No action may contain a wildcard."
  }

  assert {
    condition = alltrue(flatten([
      for name, doc in output.observability_documents.resource_policies : [
        for s in doc.policy.Statement :
        try(s.Condition.StringEquals["aws:SourceAccount"], "") == "111122223333"
        && startswith(try(s.Condition.ArnLike["aws:SourceArn"], ""), "arn:aws:${s.Principal.Service == "xray.amazonaws.com" ? "xray" : "logs"}:eu-north-1:111122223333:")
      ]
    ]))
    error_message = "Every statement names this account as aws:SourceAccount and its service's own ARNs in this account and region as aws:SourceArn."
  }

  # Log delivery may write only into the gateways' own vended log groups; X-Ray only into the two
  # Transaction Search log groups.
  assert {
    condition = alltrue(flatten([
      for name, doc in output.observability_documents.resource_policies : [
        for s in doc.policy.Statement : [
          for r in flatten([s.Resource]) :
          doc.service == "xray" ? r == "*" : contains([
            "arn:aws:logs:eu-north-1:111122223333:log-group:aws/spans:*",
            "arn:aws:logs:eu-north-1:111122223333:log-group:/aws/application-signals/data:*",
            "arn:aws:logs:eu-north-1:111122223333:log-group:/aws/vendedlogs/bedrock-agentcore/gateway/APPLICATION_LOGS/rl-tools-*:log-stream:*",
          ], r)
        ]
      ]
    ]))
    error_message = "A CloudWatch Logs resource policy names only the span log groups and the gateways' vended log groups."
  }

  # X-Ray resource policies have no resource ARN to narrow: the condition on the resource that
  # generates the traces and on the delivery source does it instead.
  assert {
    condition = alltrue(flatten([
      for name, doc in output.observability_documents.resource_policies : [
        for s in doc.policy.Statement :
        toset(flatten([s.Action])) == toset(["xray:PutTraceSegments"])
        && jsonencode(s.Condition["ForAllValues:ArnLike"]) == jsonencode({ "logs:LogGeneratingResourceArns" = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-*" })
        && s.Condition.ArnLike["aws:SourceArn"] == "arn:aws:logs:eu-north-1:111122223333:delivery-source:rl-*"
      ] if doc.service == "xray"
    ]))
    error_message = "The X-Ray policy lets log delivery write trace segments only for the lab's gateways, from the lab's delivery sources."
  }
}

run "transaction_search_is_on_at_the_free_share" {
  command = plan

  assert {
    condition     = output.observability_documents.trace_segment_destination == "CloudWatchLogs"
    error_message = "Transaction Search: X-Ray sends spans to CloudWatch Logs."
  }

  assert {
    condition     = output.observability_documents.indexing_rule.name == "Default" && output.observability_documents.indexing_rule.desired_sampling_percentage == 1
    error_message = "The Default indexing rule indexes 1 % of spans, the free share."
  }
}
