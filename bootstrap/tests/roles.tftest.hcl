# Runs with a mocked provider: no AWS credentials, no network calls to AWS. CI runs it on every PR.
#
# Two kinds of checks:
#   1. Golden files: every role, rendered for account 111122223333, must equal
#      tests/golden/<role>.json exactly (path, session length, trust policy, inline policy,
#      exclusive lists). A changed policy changes its golden file in the same pull request, so the
#      reviewer reads the full rendered policy, not only the template diff.
#   2. Rules that must hold whatever the golden files say: no wildcard actions, "*" resources only
#      for listed actions, who may hold which dangerous action, trust policies.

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

run "roles_equal_their_golden_files" {
  command = plan

  assert {
    condition = toset(keys(output.role_documents)) == toset([
      for f in fileset("tests/golden", "*.json") : trimsuffix(f, ".json")
    ])
    error_message = "Every role needs tests/golden/<role>.json, and every golden file needs a role."
  }

  assert {
    condition = alltrue([
      for role, doc in output.role_documents :
      fileexists("tests/golden/${role}.json") && jsonencode(doc) == jsonencode(jsondecode(file("tests/golden/${role}.json")))
    ])
    error_message = "Rendered roles differ from their golden files: ${join(", ", [for role, doc in output.role_documents : role if !fileexists("tests/golden/${role}.json") || jsonencode(doc) != jsonencode(try(jsondecode(file("tests/golden/${role}.json")), null))])}. Rendered: ${jsonencode({ for role, doc in output.role_documents : role => doc if !fileexists("tests/golden/${role}.json") || jsonencode(doc) != jsonencode(try(jsondecode(file("tests/golden/${role}.json")), null)) })}"
  }
}

run "statements_follow_the_wildcard_rules" {
  command = plan

  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement : [for a in flatten([s.Action]) : !strcontains(a, "*")]
        ]
      ]
    ]))
    error_message = "No action may contain a wildcard."
  }

  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement :
          s.Effect == "Allow" && length(setsubtract(keys(s), ["Sid", "Effect", "Action", "Resource", "Condition"])) == 0
        ]
      ]
    ]))
    error_message = "Statements are Allow with Sid, Effect, Action, Resource and optional Condition only: no NotAction, NotResource or Principal."
  }

  # The only actions that may run on "*": the two AgentCore creates have no resource type in the
  # service authorization reference (they are tied to a tag instead), three list calls, the two SSM
  # reads of a command's results, X-Ray segment writes, and CloudWatch metrics (which are tied to a
  # namespace instead). None of these has a resource type to narrow (ADR 0003).
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement : [
            for a in flatten([s.Action]) : contains([
              "bedrock-agentcore:CreateGateway",
              "bedrock-agentcore:CreatePolicyEngine",
              "bedrock-agentcore:ListGateways",
              "bedrock-agentcore:ListPolicyEngines",
              "ssm:DescribeParameters",
              "ssm:GetCommandInvocation",
              "ssm:ListCommandInvocations",
              "xray:PutTraceSegments",
              "cloudwatch:PutMetricData",
            ], a)
          ] if contains(flatten([s.Resource]), "*")
        ]
      ]
    ]))
    error_message = "\"Resource\": \"*\" is allowed only for the nine listed actions."
  }

  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement :
          try(s.Condition.StringEquals["aws:RequestedRegion"], "") == "eu-north-1"
          if contains(flatten([s.Resource]), "*")
        ]
      ]
    ]))
    error_message = "Every statement on \"*\" carries the region condition."
  }

  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement :
          try(s.Condition.StringEquals["aws:RequestTag/Project"], "") == "aws-reliability-lab"
          if length(setintersection(toset(flatten([s.Action])), ["bedrock-agentcore:CreateGateway", "bedrock-agentcore:CreatePolicyEngine"])) > 0
        ]
      ]
    ]))
    error_message = "Gateways and policy engines may only be created with the tag Project = aws-reliability-lab."
  }

  # S3 bucket ARNs carry no account: without this condition a bucket of the same name in another
  # account (after a delete, or created first) would be trusted. CreateBucket alone is exempt: the bucket
  # it names does not exist yet, and a new bucket is always the caller's own.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement :
          try(s.Condition.StringEquals["s3:ResourceAccount"], "") == "111122223333"
          if anytrue([for a in flatten([s.Action]) : startswith(a, "s3:")]) && toset(flatten([s.Action])) != toset(["s3:CreateBucket"])
        ]
      ]
    ]))
    error_message = "Every S3 statement other than s3:CreateBucket carries s3:ResourceAccount = the account's own ID."
  }

  assert {
    condition = alltrue([
      for role, doc in output.role_documents :
      length(jsonencode(values(doc.inline_policies)[0])) <= 10240
    ])
    error_message = "An inline policy is longer than the IAM limit of 10,240 characters."
  }
}

run "dangerous_actions_stay_where_they_belong" {
  command = plan

  # IAM: rl-plan reads its own lab roles, rl-apply passes service roles, nobody else touches IAM.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement : [
            for a in flatten([s.Action]) :
            role == "rl-plan" ? contains(["iam:GetRole", "iam:GetRolePolicy", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies", "iam:ListRoleTags"], a) :
            role == "rl-apply" ? a == "iam:PassRole" : false
            if startswith(a, "iam:")
          ]
        ]
      ]
    ]))
    error_message = "Only rl-plan (read) and rl-apply (iam:PassRole) may have IAM actions."
  }

  assert {
    condition = alltrue(flatten([
      for name, policy in output.role_documents["rl-apply"].inline_policies : [
        for s in policy.Statement :
        s.Resource == "arn:aws:iam::111122223333:role/rl/*" &&
        length(setsubtract(toset(flatten([s.Condition.StringEquals["iam:PassedToService"]])), ["lambda.amazonaws.com", "bedrock-agentcore.amazonaws.com"])) == 0
        if contains(flatten([s.Action]), "iam:PassRole")
      ]
    ]))
    error_message = "rl-apply may pass only roles under /rl/, and only to Lambda and AgentCore."
  }

  # CreateGateway with tags checks TagResource on the placeholder ARN gateway/* before the gateway has
  # an ID (first infra apply, Phase A5). IAM's literal asterisk $${*} matches that placeholder only; a
  # plain * would match every gateway in the account, the lab's and anybody else's.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement : [
            for r in flatten([s.Resource]) : !endswith(r, ":gateway/*") && !endswith(r, ":policy-engine/*")
          ]
        ]
      ]
    ]))
    error_message = "No statement may name every gateway or every policy engine; write the create-time placeholder with IAM's literal asterisk $${*}."
  }

  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement :
          role == "rl-apply"
          && toset(flatten([s.Action])) == toset(["bedrock-agentcore:TagResource"])
          && try(s.Condition.StringEquals["aws:RequestTag/Project"], "") == "aws-reliability-lab"
          && length(setsubtract(toset(try(s.Condition["ForAllValues:StringEquals"]["aws:TagKeys"], ["(missing)"])), ["Project", "Repo", "ManagedBy"])) == 0
          if anytrue([for r in flatten([s.Resource]) : endswith(r, "/$${*}")])
        ]
      ]
    ]))
    error_message = "On a create-time placeholder ARN only rl-apply may tag, only with Project = aws-reliability-lab and only the lab's three tag keys."
  }

  # CreateGateway creates the gateway's workload identity with the caller's credentials (first infra
  # apply, Phase A5). The action needs both resources of the request: the directory and the identity,
  # which is named like the gateway ID. Nothing else may touch workload identities.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement :
          role == "rl-apply"
          && toset(flatten([s.Action])) == toset(["bedrock-agentcore:CreateWorkloadIdentity"])
          && toset(flatten([s.Resource])) == toset([
            "arn:aws:bedrock-agentcore:eu-north-1:111122223333:workload-identity-directory/default",
            "arn:aws:bedrock-agentcore:eu-north-1:111122223333:workload-identity-directory/default/workload-identity/rl-tools-*",
          ])
          if anytrue([for a in flatten([s.Action]) : strcontains(a, "WorkloadIdentity")])
          || anytrue([for r in flatten([s.Resource]) : strcontains(r, ":workload-identity-directory/")])
        ]
      ]
    ]))
    error_message = "Only rl-apply may touch workload identities: CreateWorkloadIdentity in the default directory, for identities named rl-tools-*."
  }

  # Only the live tool may ever send an SSM command.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement : !contains(flatten([s.Action]), "ssm:SendCommand") if role != "rl-tool-live"
        ]
      ]
    ]))
    error_message = "ssm:SendCommand belongs to rl-tool-live only."
  }

  # And only the evidence document, only on instances tagged as the lab's. SendCommand authorizes the
  # document and each target instance; a tag condition on the document statement would never match.
  assert {
    condition = alltrue(flatten([
      for name, policy in output.role_documents["rl-tool-live"].inline_policies : [
        for s in policy.Statement :
        toset(flatten([s.Action])) == toset(["ssm:SendCommand"]) && (
          (jsonencode(flatten([s.Resource])) == jsonencode(["arn:aws:ssm:eu-north-1:111122223333:document/rl-evidence"]) && try(s.Condition, null) == null)
          || (jsonencode(flatten([s.Resource])) == jsonencode(["arn:aws:ec2:eu-north-1:111122223333:instance/*"])
          && jsonencode(s.Condition) == jsonencode({ StringEquals = { "ssm:resourceTag/Project" = "aws-reliability-lab" } }))
        ) if contains(flatten([s.Action]), "ssm:SendCommand")
      ]
    ]))
    error_message = "rl-tool-live may send the document rl-evidence and nothing else, to instances tagged Project = aws-reliability-lab only."
  }

  # Writes under live/ in the evidence bucket come from the live tool only; it may write nowhere else.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement : [
            for r in flatten([s.Resource]) :
            role == "rl-tool-live" ? r == "arn:aws:s3:::rl-evidence-111122223333-eu-north-1/live/*" : !strcontains(r, "/live/")
          ] if contains(flatten([s.Action]), "s3:PutObject")
        ]
      ]
    ]))
    error_message = "s3:PutObject under live/ belongs to rl-tool-live, and rl-tool-live writes only there."
  }

  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement :
          try(s.Condition.StringEquals["cloudwatch:namespace"], "") == "bedrock-agentcore"
          if contains(flatten([s.Action]), "cloudwatch:PutMetricData")
        ]
      ]
    ]))
    error_message = "cloudwatch:PutMetricData only into the namespace bedrock-agentcore."
  }

  # The live gateway: rl-agent calls it, rl-apply manages it (policy creation calls the gateway).
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement : contains(["rl-agent", "rl-apply"], role)
          if contains(flatten([s.Action]), "bedrock-agentcore:InvokeGateway") && anytrue([
            for r in flatten([s.Resource]) : endswith(r, ":gateway/rl-tools-live-*") || endswith(r, ":gateway/rl-tools-*")
          ])
        ]
      ]
    ]))
    error_message = "Only rl-agent and rl-apply may invoke the live gateway."
  }

  assert {
    condition = toset(flatten([
      for name, policy in output.role_documents["rl-agent"].inline_policies : [
        for s in policy.Statement : flatten([s.Action])
      ]
    ])) == toset(["bedrock:InvokeModel", "bedrock-agentcore:InvokeGateway", "logs:CreateLogStream", "logs:PutLogEvents", "xray:PutTraceSegments", "cloudwatch:PutMetricData"])
    error_message = "rl-agent has two business permissions (one model, both gateways) and its own telemetry, nothing else."
  }

  assert {
    condition = alltrue(flatten([
      for name, policy in output.role_documents["rl-agent"].inline_policies : [
        for s in policy.Statement :
        toset(flatten([s.Resource])) == toset([
          "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-cases-*",
          "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-live-*",
        ]) if contains(flatten([s.Action]), "bedrock-agentcore:InvokeGateway")
      ]
    ]))
    error_message = "rl-agent invokes exactly the two lab gateways."
  }

  # Only gateway roles may invoke a tool function directly.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in doc.inline_policies : [
          for s in policy.Statement : !contains(flatten([s.Action]), "lambda:InvokeFunction") if !startswith(role, "rl-gateway-")
        ]
      ]
    ]))
    error_message = "lambda:InvokeFunction belongs to the gateway roles only."
  }

  # The acceptance check "rl-triage cannot call the live gateway" starts here.
  assert {
    condition = alltrue(flatten([
      for name, policy in output.role_documents["rl-triage"].inline_policies : [
        for s in policy.Statement : alltrue([
          for r in flatten([s.Resource]) : endswith(r, ":gateway/rl-tools-cases-*")
        ]) if contains(flatten([s.Action]), "bedrock-agentcore:InvokeGateway")
      ]
    ]))
    error_message = "rl-triage may invoke the cases gateway and nothing else."
  }

  assert {
    condition = toset(flatten([
      for name, policy in output.role_documents["rl-triage"].inline_policies : [
        for s in policy.Statement : flatten([s.Action])
      ]
    ])) == toset(["bedrock:InvokeModel", "bedrock-agentcore:InvokeGateway"])
    error_message = "rl-triage has two business permissions: one model and the cases gateway."
  }
}

run "trust_and_shape_of_every_role" {
  command = plan

  assert {
    condition = alltrue([
      for role, doc in output.role_documents :
      doc.max_session_duration == 3600 && length(doc.managed_policy_arns) == 0 && toset(doc.exclusive_inline) == toset([role]) && toset(keys(doc.inline_policies)) == toset([role])
    ])
    error_message = "Every role: one-hour sessions, exactly one inline policy named like the role, no managed policy."
  }

  assert {
    condition = alltrue([
      for role, doc in output.role_documents :
      doc.path == (contains(["rl-plan", "rl-apply", "rl-triage"], role) ? "/" : "/rl/")
    ])
    error_message = "Service roles live under /rl/ (the only path rl-apply may pass); the owner's roles under /."
  }

  assert {
    condition     = jsonencode(output.role_documents["rl-plan"].trust_policy.Statement[0].Principal) == jsonencode({ AWS = ["arn:aws:iam::111122223333:user/reader"] }) && jsonencode(output.role_documents["rl-triage"].trust_policy.Statement[0].Principal) == jsonencode({ AWS = ["arn:aws:iam::111122223333:user/reader"] })
    error_message = "rl-plan and rl-triage trust exactly reader_principal_arns."
  }

  assert {
    condition     = jsonencode(output.role_documents["rl-apply"].trust_policy.Statement[0].Principal) == jsonencode({ AWS = ["arn:aws:iam::111122223333:user/admin"] })
    error_message = "rl-apply trusts exactly apply_principal_arns."
  }

  assert {
    condition = alltrue([
      for role, doc in output.role_documents :
      length(doc.trust_policy.Statement) == 1 && doc.trust_policy.Statement[0].Action == "sts:AssumeRole"
    ])
    error_message = "Every trust policy has one statement that allows sts:AssumeRole only."
  }

  assert {
    condition = alltrue([
      for role, doc in output.role_documents :
      jsonencode(doc.trust_policy.Statement[0].Condition) == jsonencode({
        StringEquals = { "aws:SourceAccount" = "111122223333" }
        ArnLike      = { "aws:SourceArn" = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/${trimprefix(role, "rl-gateway-") == "cases" ? "rl-tools-cases" : "rl-tools-live"}-*" }
      }) if startswith(role, "rl-gateway-")
    ])
    error_message = "A gateway role may be assumed only by AgentCore for its own gateway in this account."
  }

  assert {
    condition     = toset([for role, doc in output.role_documents : role if startswith(role, "rl-gateway-")]) == toset(["rl-gateway-cases", "rl-gateway-live"])
    error_message = "There are exactly two gateway roles, one per gateway."
  }

  assert {
    condition = alltrue([
      for role, doc in output.role_documents :
      jsonencode(doc.trust_policy.Statement[0].Principal) == jsonencode({ Service = "lambda.amazonaws.com" })
      if startswith(role, "rl-tool-")
    ])
    error_message = "A tool function role is assumed by Lambda only."
  }

  assert {
    condition = jsonencode(output.role_documents["rl-agent"].trust_policy.Statement[0]) == jsonencode({
      Action = "sts:AssumeRole"
      Condition = {
        ArnLike      = { "aws:SourceArn" = "arn:aws:bedrock-agentcore:eu-north-1:111122223333:runtime/rl_agent-*" }
        StringEquals = { "aws:SourceAccount" = "111122223333" }
      }
      Effect    = "Allow"
      Principal = { Service = "bedrock-agentcore.amazonaws.com" }
      Sid       = "AgentCoreRuntime"
    })
    error_message = "rl-agent may be assumed only by AgentCore Runtime for the lab's runtime in this account."
  }
}

run "rejects_account_root_reader" {
  command = plan
  variables {
    reader_principal_arns = ["arn:aws:iam::111122223333:root"]
  }
  expect_failures = [var.reader_principal_arns]
}

run "rejects_wildcard_admin" {
  command = plan
  variables {
    apply_principal_arns = ["*"]
  }
  expect_failures = [var.apply_principal_arns]
}

run "rejects_empty_admin_list" {
  command = plan
  variables {
    apply_principal_arns = []
  }
  expect_failures = [var.apply_principal_arns]
}

run "rejects_a_runtime_name_with_a_hyphen" {
  command = plan
  variables {
    agent_runtime_name = "rl-agent"
  }
  expect_failures = [var.agent_runtime_name]
}

run "rejects_inference_profile_id" {
  command = plan
  variables {
    model_id = "eu.amazon.nova-lite-v1:0"
  }
  expect_failures = [var.model_id]
}
