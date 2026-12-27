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

  # The one managed policy (its ARN is computed by AWS; the mock fills in what AWS would return).
  mock_resource "aws_iam_policy" {
    override_during = plan
    defaults = {
      arn = "arn:aws:iam::111122223333:policy/rl/rl-agent-stack"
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
    condition = alltrue([
      for name, doc in output.managed_policy_documents :
      fileexists("tests/golden/managed/${name}.json") && jsonencode(doc) == jsonencode(jsondecode(file("tests/golden/managed/${name}.json")))
    ]) && toset(keys(output.managed_policy_documents)) == toset([for f in fileset("tests/golden/managed", "*.json") : trimsuffix(f, ".json")])
    error_message = "Managed policies differ from their golden files. Rendered managed policies: ${jsonencode({ for name, doc in output.managed_policy_documents : name => doc if !fileexists("tests/golden/managed/${name}.json") || jsonencode(doc) != jsonencode(try(jsondecode(file("tests/golden/managed/${name}.json")), null)) })}"
  }

  assert {
    condition = alltrue([
      for part, doc in output.unattached_policy_parts :
      fileexists("tests/golden/parts/${part}.json") && jsonencode(doc) == jsonencode(jsondecode(file("tests/golden/parts/${part}.json")))
    ])
    error_message = "Policy parts differ from their golden files. Rendered policy parts: ${jsonencode({ for part, doc in output.unattached_policy_parts : part => doc if !fileexists("tests/golden/parts/${part}.json") || jsonencode(doc) != jsonencode(try(jsondecode(file("tests/golden/parts/${part}.json")), null)) })}"
  }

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
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement : [for a in flatten([try(s.Action, []), try(s.NotAction, [])]) : !strcontains(a, "*")]
        ]
      ]
    ]))
    error_message = "No action may contain a wildcard, not even in a Deny."
  }

  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement :
          s.Effect == "Allow" ? contains(keys(s), "Action") && length(setsubtract(keys(s), ["Sid", "Effect", "Action", "Resource", "Condition"])) == 0 : (
            s.Effect == "Deny" && doc.path == "/rl/ci/" && !contains(flatten([s.Resource]), "*")
            && length(setsubtract(keys(s), ["Sid", "Effect", "Action", "NotAction", "Resource"])) == 0
          )
        ]
      ]
    ]))
    error_message = "Allow statements have Sid, Effect, Action, Resource and optional Condition only (no NotAction, NotResource or Principal). Deny statements are only in the CI roles under /rl/ci/, without a condition and never on \"*\"."
  }

  # The only actions that may run on "*": the three AgentCore creates have no resource type in the
  # service authorization reference (they are tied to a tag instead), six list calls, the two SSM
  # reads of a command's results, four X-Ray writes and sampling reads, and CloudWatch metrics
  # (which are tied to a namespace instead). None of these has a resource type to narrow (ADR 0003;
  # Brief 7 adds the runtime create, the three runtime lists and three X-Ray actions).
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement : [
            for a in flatten([try(s.Action, [])]) : contains([
              "bedrock-agentcore:CreateGateway",
              "bedrock-agentcore:CreatePolicyEngine",
              "bedrock-agentcore:CreateAgentRuntime",
              "bedrock-agentcore:ListGateways",
              "bedrock-agentcore:ListPolicyEngines",
              "bedrock-agentcore:ListAgentRuntimes",
              "bedrock-agentcore:ListAgentRuntimeVersions",
              "bedrock-agentcore:ListAgentRuntimeEndpoints",
              "ssm:DescribeParameters",
              "ssm:GetCommandInvocation",
              "ssm:ListCommandInvocations",
              "xray:PutTraceSegments",
              "xray:PutTelemetryRecords",
              "xray:GetSamplingRules",
              "xray:GetSamplingTargets",
              "cloudwatch:PutMetricData",
            ], a)
          ] if contains(flatten([s.Resource]), "*")
        ]
      ]
    ]))
    error_message = "\"Resource\": \"*\" is allowed only for the sixteen listed actions."
  }

  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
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
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement :
          try(s.Condition.StringEquals["aws:RequestTag/Project"], "") == "aws-reliability-lab"
          if length(setintersection(toset(flatten([try(s.Action, [])])), ["bedrock-agentcore:CreateGateway", "bedrock-agentcore:CreatePolicyEngine", "bedrock-agentcore:CreateAgentRuntime"])) > 0
        ]
      ]
    ]))
    error_message = "Gateways, policy engines and agent runtimes may only be created with the tag Project = aws-reliability-lab."
  }

  # S3 bucket ARNs carry no account: without this condition a bucket of the same name in another
  # account (after a delete, or created first) would be trusted. CreateBucket alone is exempt: the bucket
  # it names does not exist yet, and a new bucket is always the caller's own.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement :
          try(s.Condition.StringEquals["s3:ResourceAccount"], "") == "111122223333"
          if s.Effect == "Allow" && anytrue([for a in flatten([try(s.Action, [])]) : startswith(a, "s3:")]) && toset(flatten([try(s.Action, [])])) != toset(["s3:CreateBucket"])
        ]
      ]
    ]))
    error_message = "Every S3 Allow statement other than s3:CreateBucket carries s3:ResourceAccount = the account's own ID."
  }

  assert {
    condition = alltrue([
      for role, doc in output.role_documents :
      length(jsonencode(values(doc.inline_policies)[0])) <= 10240
    ])
    error_message = "An inline policy is longer than the IAM limit of 10,240 characters."
  }

  assert {
    condition = alltrue([
      for name, doc in output.managed_policy_documents : length(jsonencode(doc.policy)) <= 6144
    ])
    error_message = "A managed policy is longer than the IAM limit of 6,144 characters."
  }
}

run "dangerous_actions_stay_where_they_belong" {
  command = plan

  # IAM: rl-plan reads its own lab roles; rl-apply and rl-ci-agent-deploy pass roles and create the
  # runtime identity's service-linked role; nobody else touches IAM. Deny statements name IAM reads
  # in NotAction only.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement : [
            for a in flatten([try(s.Action, [])]) :
            role == "rl-plan" ? contains(["iam:GetRole", "iam:GetRolePolicy", "iam:ListRolePolicies", "iam:ListAttachedRolePolicies", "iam:ListRoleTags"], a) :
            contains(["rl-apply", "rl-ci-agent-deploy"], role) ? contains(["iam:PassRole", "iam:CreateServiceLinkedRole"], a) : false
            if startswith(a, "iam:") && s.Effect == "Allow"
          ]
        ]
      ]
    ]))
    error_message = "Only rl-plan (read), rl-apply and rl-ci-agent-deploy (iam:PassRole, iam:CreateServiceLinkedRole) may have IAM actions."
  }

  assert {
    condition = alltrue(flatten([
      for name, policy in merge(output.role_documents["rl-ci-agent-deploy"].inline_policies, output.role_documents["rl-ci-agent-deploy"].managed_policies) : [
        for s in policy.Statement :
        s.Resource == "arn:aws:iam::111122223333:role/rl/rl-agent" &&
        jsonencode(s.Condition) == jsonencode({ StringEquals = { "iam:PassedToService" = "bedrock-agentcore.amazonaws.com" } })
        if contains(flatten([try(s.Action, [])]), "iam:PassRole")
      ]
    ]))
    error_message = "rl-ci-agent-deploy may pass rl-agent to AgentCore and nothing else."
  }

  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement :
          contains(["rl-apply", "rl-ci-agent-deploy"], role)
          && toset(flatten([s.Action])) == toset(["iam:CreateServiceLinkedRole"])
          && s.Resource == "arn:aws:iam::111122223333:role/aws-service-role/runtime-identity.bedrock-agentcore.amazonaws.com/AWSServiceRoleForBedrockAgentCoreRuntimeIdentity"
          && jsonencode(s.Condition) == jsonencode({ StringEquals = { "iam:AWSServiceName" = "runtime-identity.bedrock-agentcore.amazonaws.com" } })
          if contains(flatten([try(s.Action, [])]), "iam:CreateServiceLinkedRole")
        ]
      ]
    ]))
    error_message = "Only rl-apply and rl-ci-agent-deploy may create a service-linked role, and only the runtime identity's."
  }

  assert {
    condition = alltrue(flatten([
      for name, policy in merge(output.role_documents["rl-apply"].inline_policies, output.role_documents["rl-apply"].managed_policies) : [
        for s in policy.Statement :
        s.Resource == "arn:aws:iam::111122223333:role/rl/*" &&
        length(setsubtract(toset(flatten([s.Condition.StringEquals["iam:PassedToService"]])), ["lambda.amazonaws.com", "bedrock-agentcore.amazonaws.com"])) == 0
        if contains(flatten([try(s.Action, [])]), "iam:PassRole")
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
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement : [
            for r in flatten([s.Resource]) : !endswith(r, ":gateway/*") && !endswith(r, ":policy-engine/*") && !endswith(r, ":runtime/*")
          ]
        ]
      ]
    ]))
    error_message = "No statement may name every gateway, policy engine or runtime; write the create-time placeholder with IAM's literal asterisk $${*}."
  }

  # CreateAgentRuntime also creates the DEFAULT endpoint, and IAM checks CreateAgentRuntimeEndpoint on
  # the placeholder runtime/* before the runtime has an ID (first infra-agent apply, run 50341105863).
  # That one action is allowed there without tag conditions, because it takes no tags; nothing else is.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement :
          contains(["rl-apply", "rl-ci-agent-deploy"], role) && (
            (
              toset(flatten([try(s.Action, [])])) == toset(["bedrock-agentcore:TagResource"])
              && try(s.Condition.StringEquals["aws:RequestTag/Project"], "") == "aws-reliability-lab"
              && length(setsubtract(toset(try(s.Condition["ForAllValues:StringEquals"]["aws:TagKeys"], ["(missing)"])), ["Project", "Repo", "ManagedBy"])) == 0
            )
            || (
              toset(flatten([try(s.Action, [])])) == toset(["bedrock-agentcore:CreateAgentRuntimeEndpoint"])
              && alltrue([for r in flatten([s.Resource]) : endswith(r, ":runtime/$${*}")])
            )
          )
          if anytrue([for r in flatten([s.Resource]) : endswith(r, "/$${*}")])
        ]
      ]
    ]))
    error_message = "On a create-time placeholder ARN only rl-apply and rl-ci-agent-deploy may act: tag with Project = aws-reliability-lab and the lab's three tag keys, or create the DEFAULT endpoint of a new runtime."
  }

  # CreateGateway creates the gateway's workload identity with the caller's credentials (first infra
  # apply, Phase A5). The action needs both resources of the request: the directory and the identity,
  # which is named like the gateway ID. CreateAgentRuntime and DeleteAgentRuntime do the same for the
  # runtime's identity (PLAN.md, A0). CreateAgentRuntime then tags the runtime's identity with the
  # runtime's tags (second infra-agent apply, run 50783685597), and IAM checks that TagResource on
  # the directory too (third apply, run 50800436826): the same two resources as the create, with
  # Project = aws-reliability-lab and the lab's three tag keys. Nothing else may touch workload identities.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement :
          (
            role == "rl-apply"
            && toset(flatten([try(s.Action, [])])) == toset(["bedrock-agentcore:CreateWorkloadIdentity"])
            && toset(flatten([s.Resource])) == toset([
              "arn:aws:bedrock-agentcore:eu-north-1:111122223333:workload-identity-directory/default",
              "arn:aws:bedrock-agentcore:eu-north-1:111122223333:workload-identity-directory/default/workload-identity/rl-tools-*",
            ])
            ) || (
            contains(["rl-apply", "rl-ci-agent-deploy"], role)
            && toset(flatten([try(s.Action, [])])) == toset(["bedrock-agentcore:CreateWorkloadIdentity", "bedrock-agentcore:DeleteWorkloadIdentity"])
            && toset(flatten([s.Resource])) == toset([
              "arn:aws:bedrock-agentcore:eu-north-1:111122223333:workload-identity-directory/default",
              "arn:aws:bedrock-agentcore:eu-north-1:111122223333:workload-identity-directory/default/workload-identity/rl_agent-*",
            ])
            ) || (
            contains(["rl-apply", "rl-ci-agent-deploy"], role)
            && toset(flatten([try(s.Action, [])])) == toset(["bedrock-agentcore:TagResource"])
            && toset(flatten([s.Resource])) == toset([
              "arn:aws:bedrock-agentcore:eu-north-1:111122223333:workload-identity-directory/default",
              "arn:aws:bedrock-agentcore:eu-north-1:111122223333:workload-identity-directory/default/workload-identity/rl_agent-*",
            ])
            && try(s.Condition.StringEquals["aws:RequestTag/Project"], "") == "aws-reliability-lab"
            && length(setsubtract(toset(try(s.Condition["ForAllValues:StringEquals"]["aws:TagKeys"], ["(missing)"])), ["Project", "Repo", "ManagedBy"])) == 0
          )
          if anytrue([for a in flatten([try(s.Action, [])]) : strcontains(a, "WorkloadIdentity")])
          || anytrue([for r in flatten([s.Resource]) : strcontains(r, ":workload-identity-directory/")])
        ]
      ]
    ]))
    error_message = "Only rl-apply (gateways and runtime) and rl-ci-agent-deploy (runtime) may touch workload identities, in the default directory, for identities named rl-tools-* or rl_agent-*; tagging only rl_agent-* and its directory, with the lab's tags."
  }

  # Only the live tool may ever send an SSM command.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement : !contains(flatten([try(s.Action, [])]), "ssm:SendCommand") if role != "rl-tool-live"
        ]
      ]
    ]))
    error_message = "ssm:SendCommand belongs to rl-tool-live only."
  }

  # And only the evidence document, only on the nodes that take part in live triage. SendCommand
  # authorizes the document and each target instance; a tag condition on the document statement would
  # never match.
  assert {
    condition = alltrue(flatten([
      for name, policy in merge(output.role_documents["rl-tool-live"].inline_policies, output.role_documents["rl-tool-live"].managed_policies) : [
        for s in policy.Statement :
        toset(flatten([try(s.Action, [])])) == toset(["ssm:SendCommand"]) && (
          (jsonencode(flatten([s.Resource])) == jsonencode(["arn:aws:ssm:eu-north-1:111122223333:document/rl-evidence"]) && try(s.Condition, null) == null)
          || (jsonencode(flatten([s.Resource])) == jsonencode(["arn:aws:ec2:eu-north-1:111122223333:instance/*"])
          && jsonencode(s.Condition) == jsonencode({ StringEquals = { "ssm:resourceTag/RlLiveTarget" = "true" } }))
        ) if contains(flatten([try(s.Action, [])]), "ssm:SendCommand")
      ]
    ]))
    error_message = "rl-tool-live may send the document rl-evidence and nothing else, to instances tagged RlLiveTarget = true only."
  }

  # Writes under live/ in the evidence bucket come from the live tool only; it may write nowhere else.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement : [
            for r in flatten([s.Resource]) :
            role == "rl-tool-live" ? r == "arn:aws:s3:::rl-evidence-111122223333-eu-north-1/live/*" : !strcontains(r, "/live/")
          ] if contains(flatten([try(s.Action, [])]), "s3:PutObject")
        ]
      ]
    ]))
    error_message = "s3:PutObject under live/ belongs to rl-tool-live, and rl-tool-live writes only there."
  }

  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement :
          try(s.Condition.StringEquals["cloudwatch:namespace"], "") == "bedrock-agentcore"
          if contains(flatten([try(s.Action, [])]), "cloudwatch:PutMetricData")
        ]
      ]
    ]))
    error_message = "cloudwatch:PutMetricData only into the namespace bedrock-agentcore."
  }

  # The live gateway: rl-agent calls it, rl-apply manages it (policy creation calls the gateway).
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement : contains(["rl-agent", "rl-apply"], role)
          if contains(flatten([try(s.Action, [])]), "bedrock-agentcore:InvokeGateway") && anytrue([
            for r in flatten([s.Resource]) : endswith(r, ":gateway/rl-tools-live-*") || endswith(r, ":gateway/rl-tools-*")
          ])
        ]
      ]
    ]))
    error_message = "Only rl-agent and rl-apply may invoke the live gateway."
  }

  assert {
    condition = toset(flatten([
      for name, policy in merge(output.role_documents["rl-agent"].inline_policies, output.role_documents["rl-agent"].managed_policies) : [
        for s in policy.Statement : flatten([try(s.Action, [])])
      ]
      ])) == toset([
      "bedrock:InvokeModel", "bedrock-agentcore:InvokeGateway", "s3:GetObject", "s3:GetObjectVersion",
      "logs:CreateLogGroup", "logs:DescribeLogStreams", "logs:DescribeLogGroups", "logs:CreateLogStream", "logs:PutLogEvents",
      "xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets", "cloudwatch:PutMetricData",
    ])
    error_message = "rl-agent has two business permissions (one model, both gateways), reads its zip, and writes its own telemetry, nothing else."
  }

  # Its one AgentCore action is calling a gateway: it can never change a runtime, an endpoint or a
  # gateway, not even its own.
  assert {
    condition = alltrue(flatten([
      for name, policy in merge(output.role_documents["rl-agent"].inline_policies, output.role_documents["rl-agent"].managed_policies) : [
        for s in policy.Statement : [
          for a in flatten([try(s.Action, [])]) : a == "bedrock-agentcore:InvokeGateway" if startswith(a, "bedrock-agentcore:")
        ]
      ]
    ]))
    error_message = "rl-agent has no AgentCore control-plane action."
  }

  assert {
    condition = alltrue(flatten([
      for name, policy in merge(output.role_documents["rl-agent"].inline_policies, output.role_documents["rl-agent"].managed_policies) : [
        for s in policy.Statement :
        s.Resource == "arn:aws:s3:::rl-artifacts-111122223333-eu-north-1/agent/*"
        if anytrue([for a in flatten([try(s.Action, [])]) : startswith(a, "s3:")])
      ]
    ]))
    error_message = "rl-agent reads S3 only under agent/ in the artifacts bucket."
  }

  assert {
    condition = alltrue(flatten([
      for name, policy in merge(output.role_documents["rl-agent"].inline_policies, output.role_documents["rl-agent"].managed_policies) : [
        for s in policy.Statement :
        toset(flatten([s.Resource])) == toset([
          "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-cases-*",
          "arn:aws:bedrock-agentcore:eu-north-1:111122223333:gateway/rl-tools-live-*",
        ]) if contains(flatten([try(s.Action, [])]), "bedrock-agentcore:InvokeGateway")
      ]
    ]))
    error_message = "rl-agent invokes exactly the two lab gateways."
  }

  # Only gateway roles may invoke a tool function directly.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement : !contains(flatten([try(s.Action, [])]), "lambda:InvokeFunction") if !startswith(role, "rl-gateway-")
        ]
      ]
    ]))
    error_message = "lambda:InvokeFunction belongs to the gateway roles only."
  }

  # The acceptance check "rl-triage cannot call the live gateway" starts here.
  assert {
    condition = alltrue(flatten([
      for name, policy in merge(output.role_documents["rl-triage"].inline_policies, output.role_documents["rl-triage"].managed_policies) : [
        for s in policy.Statement : alltrue([
          for r in flatten([s.Resource]) : endswith(r, ":gateway/rl-tools-cases-*")
        ]) if contains(flatten([try(s.Action, [])]), "bedrock-agentcore:InvokeGateway")
      ]
    ]))
    error_message = "rl-triage may invoke the cases gateway and nothing else."
  }

  assert {
    condition = toset(flatten([
      for name, policy in merge(output.role_documents["rl-triage"].inline_policies, output.role_documents["rl-triage"].managed_policies) : [
        for s in policy.Statement : flatten([try(s.Action, [])])
      ]
    ])) == toset(["bedrock:InvokeModel", "bedrock-agentcore:InvokeGateway"])
    error_message = "rl-triage has two business permissions: one model and the cases gateway."
  }
}

run "shared_parts_and_ci_roles" {
  command = plan

  # The agent statements are written once (policies/parts/): the deploy role and rl-apply carry every
  # statement of agent-stack (through the managed policy rl-agent-stack), and the CI plan role and
  # rl-plan every statement of agent-read (in their inline policies).
  assert {
    condition = alltrue(flatten([
      for part, roles in { "agent-stack" = ["rl-apply", "rl-ci-agent-deploy"], "agent-read" = ["rl-plan", "rl-ci-agent-plan"] } : [
        for role in roles : [
          for statement in output.policy_parts[part] : contains([
            for s in flatten([for p in values(merge(output.role_documents[role].inline_policies, output.role_documents[role].managed_policies)) : p.Statement]) : jsonencode(s)
          ], jsonencode(statement))
        ]
      ]
    ]))
    error_message = "rl-apply and rl-ci-agent-deploy must carry every statement of agent-stack, rl-plan and rl-ci-agent-plan every statement of agent-read."
  }

  # Runtime IDs are <name>-<10 characters>, and IAM's * also matches "/". The operator's runtime ARN
  # therefore ends in ten "?", so that it can never match an endpoint ARN such as .../DEFAULT.
  assert {
    condition = toset(flatten([
      for s in output.policy_parts["rl-operator-agent"] : flatten([s.Resource])
      ])) == toset([
      "arn:aws:bedrock-agentcore:eu-north-1:111122223333:runtime/rl_agent-??????????",
      "arn:aws:bedrock-agentcore:eu-north-1:111122223333:runtime/rl_agent-??????????/runtime-endpoint/live",
      "arn:aws:ssm:eu-north-1:111122223333:parameter/rl/agent/enabled",
    ])
    error_message = "The agent part of rl-operator names the runtime, its endpoint live and the kill switch parameter, nothing else."
  }

  # rl-operator holds exactly that part, in its one inline policy, and no managed policy.
  assert {
    condition = (
      jsonencode(output.role_documents["rl-operator"].inline_policies["rl-operator"].Statement) == jsonencode(output.policy_parts["rl-operator-agent"])
      && length(output.role_documents["rl-operator"].managed_policy_arns) == 0
    )
    error_message = "rl-operator's policy is the part rl-operator-agent and nothing else."
  }

  # Only the operator may call the runtime or stop its sessions. (rl-apply creates the kill switch
  # parameter in infra/, so PutParameter on it is not the operator's alone.)
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for name, policy in merge(doc.inline_policies, doc.managed_policies) : [
          for s in policy.Statement : role == "rl-operator"
          if s.Effect == "Allow" && length(setintersection(toset(flatten([try(s.Action, [])])), ["bedrock-agentcore:InvokeAgentRuntime", "bedrock-agentcore:StopRuntimeSession"])) > 0
        ]
      ]
    ]))
    error_message = "Only rl-operator may invoke the agent runtime or stop its sessions."
  }

  # Neither CI role reaches the gateways, the policy engine, the tools or the Brief 6 state.
  assert {
    condition = alltrue(flatten([
      for role in ["rl-ci-agent-plan", "rl-ci-agent-deploy"] : [
        for s in flatten([for p in values(merge(output.role_documents[role].inline_policies, output.role_documents[role].managed_policies)) : p.Statement]) : [
          for r in flatten([s.Resource]) :
          !strcontains(r, ":gateway/") && !strcontains(r, ":policy-engine/") && !strcontains(r, ":function:") && !strcontains(r, "rl-evidence")
          && (s.Effect == "Deny" || (!strcontains(r, "/infra/") && !strcontains(r, "/bootstrap/") && !endswith(r, "/infra/terraform.tfstate")))
        ]
      ]
    ]))
    error_message = "The CI roles reach the agent stack only: no gateway, policy engine, function, evidence or Brief 6 state."
  }

  assert {
    condition = alltrue([
      for role in ["rl-ci-agent-plan", "rl-ci-agent-deploy"] :
      length([
        for s in flatten([for p in values(merge(output.role_documents[role].inline_policies, output.role_documents[role].managed_policies)) : p.Statement]) : s
        if s.Effect == "Deny" && toset(flatten([s.Resource])) == toset([
          "arn:aws:iam::111122223333:role/rl/ci/*",
          "arn:aws:iam::111122223333:policy/rl/rl-agent-stack",
          "arn:aws:iam::111122223333:oidc-provider/token.actions.githubusercontent.com",
          "arn:aws:s3:::tfstate-111122223333-eu-north-1/project47/bootstrap/*",
          "arn:aws:s3:::tfstate-111122223333-eu-north-1/project47/infra/*",
        ])
      ]) == 1
    ])
    error_message = "Each CI role denies everything but reads on the CI roles, the shared managed policy and the OIDC provider, and everything on the Brief 6 state keys."
  }

  # The plan role writes nothing but its state lock and plan files, and otherwise only reads.
  assert {
    condition = alltrue(flatten([
      for s in values(output.role_documents["rl-ci-agent-plan"].inline_policies)[0].Statement : [
        for r in flatten([s.Resource]) :
        endswith(r, "/project47/infra-agent/terraform.tfstate.tflock") || endswith(r, "/project47/plans/*")
      ] if s.Effect == "Allow" && length(setintersection(toset(flatten([s.Action])), ["s3:PutObject", "s3:DeleteObject"])) > 0
    ]))
    error_message = "rl-ci-agent-plan writes only its state lock and plan files."
  }

  assert {
    condition = alltrue(flatten([
      for s in values(output.role_documents["rl-ci-agent-plan"].inline_policies)[0].Statement : [
        for a in flatten([s.Action]) :
        contains(["s3:PutObject", "s3:DeleteObject"], a) || can(regex("^[a-z0-9-]+:(Get|List|Describe)[A-Za-z]*$", a))
      ] if s.Effect == "Allow"
    ]))
    error_message = "rl-ci-agent-plan only reads, apart from S3 writes on its lock and plan files."
  }
}

run "trust_and_shape_of_every_role" {
  command = plan

  assert {
    condition = alltrue([
      for role, doc in output.role_documents :
      doc.max_session_duration == 3600 && toset(doc.exclusive_inline) == toset([role]) && toset(keys(doc.inline_policies)) == toset([role])
      && jsonencode(sort(doc.managed_policy_arns)) == jsonencode(contains(["rl-apply", "rl-ci-agent-deploy"], role) ? ["arn:aws:iam::111122223333:policy/rl/rl-agent-stack"] : [])
    ])
    error_message = "Every role: one-hour sessions, exactly one inline policy named like the role. The one managed policy, rl-agent-stack, is attached to rl-apply and rl-ci-agent-deploy and to no other role."
  }

  assert {
    condition = alltrue([
      for role, doc in output.role_documents :
      doc.path == (contains(["rl-plan", "rl-apply", "rl-triage", "rl-operator"], role) ? "/" : startswith(role, "rl-ci-") ? "/rl/ci/" : "/rl/")
    ])
    error_message = "Service roles live under /rl/ (the only path rl-apply may pass), GitHub Actions roles under /rl/ci/, the owner's roles under /."
  }

  assert {
    condition     = jsonencode(output.role_documents["rl-plan"].trust_policy.Statement[0].Principal) == jsonencode({ AWS = ["arn:aws:iam::111122223333:user/reader"] }) && jsonencode(output.role_documents["rl-triage"].trust_policy.Statement[0].Principal) == jsonencode({ AWS = ["arn:aws:iam::111122223333:user/reader"] })
    error_message = "rl-plan and rl-triage trust exactly reader_principal_arns."
  }

  assert {
    condition     = jsonencode(output.role_documents["rl-apply"].trust_policy.Statement[0].Principal) == jsonencode({ AWS = ["arn:aws:iam::111122223333:user/admin"] })
    error_message = "rl-apply trusts exactly apply_principal_arns."
  }

  # The operator calls the agent, which spends money and reaches the node: the owner's admin identity,
  # never the reader that Claude uses (K2).
  assert {
    condition     = jsonencode(output.role_documents["rl-operator"].trust_policy.Statement[0].Principal) == jsonencode({ AWS = ["arn:aws:iam::111122223333:user/admin"] })
    error_message = "rl-operator trusts exactly apply_principal_arns, never the readers."
  }

  assert {
    condition = alltrue([
      for role, doc in output.role_documents :
      length(doc.trust_policy.Statement) == 1 && doc.trust_policy.Statement[0].Action == "sts:AssumeRole"
      if !startswith(role, "rl-ci-")
    ])
    error_message = "Every trust policy outside /rl/ci/ has one statement that allows sts:AssumeRole only."
  }

  # GitHub Actions (PLAN.md decision D1): the OIDC provider only, StringEquals only, the audience and
  # the subject in every statement, besides them only workflow, job_workflow_ref and ref.
  assert {
    condition = alltrue(flatten([
      for role, doc in output.role_documents : [
        for s in doc.trust_policy.Statement :
        s.Effect == "Allow" && s.Action == "sts:AssumeRoleWithWebIdentity"
        && jsonencode(s.Principal) == jsonencode({ Federated = "arn:aws:iam::111122223333:oidc-provider/token.actions.githubusercontent.com" })
        && keys(s.Condition) == ["StringEquals"]
        && s.Condition.StringEquals["token.actions.githubusercontent.com:aud"] == "sts.amazonaws.com"
        && length(s.Condition.StringEquals["token.actions.githubusercontent.com:sub"]) == 1
        && startswith(s.Condition.StringEquals["token.actions.githubusercontent.com:sub"][0], "repo:pdobesh@354404008/project47@1499406547:")
        && length(setsubtract(keys(s.Condition.StringEquals), [for c in ["aud", "sub", "workflow", "job_workflow_ref", "ref"] : "token.actions.githubusercontent.com:${c}"])) == 0
      ] if startswith(role, "rl-ci-")
    ]))
    error_message = "A CI role trusts this repository's GitHub OIDC tokens only, with StringEquals on aud, sub and at most workflow, job_workflow_ref and ref."
  }

  assert {
    condition = alltrue([
      for s in output.role_documents["rl-ci-agent-deploy"].trust_policy.Statement :
      s.Condition.StringEquals["token.actions.githubusercontent.com:sub"] == ["repo:pdobesh@354404008/project47@1499406547:environment:prod"]
      && s.Condition.StringEquals["token.actions.githubusercontent.com:ref"] == ["refs/heads/main"]
      && length(s.Condition.StringEquals["token.actions.githubusercontent.com:job_workflow_ref"]) > 0
    ])
    error_message = "rl-ci-agent-deploy is assumed only by a job in the environment prod, on main, from a named workflow file."
  }

  assert {
    condition = [
      for s in output.role_documents["rl-ci-agent-plan"].trust_policy.Statement :
      s.Condition.StringEquals["token.actions.githubusercontent.com:job_workflow_ref"] if s.Sid == "Main"
    ] == [["pdobesh/project47/.github/workflows/terraform.yml@refs/heads/main"]]
    error_message = "On main, rl-ci-agent-plan is assumed from terraform.yml only."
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
