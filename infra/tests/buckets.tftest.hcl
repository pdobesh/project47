# Runs with a mocked provider: no AWS credentials, no network calls to AWS. CI runs it on every PR.
#
# Two kinds of checks, as in bootstrap/:
#   1. Golden files: every bucket, rendered for account 111122223333, must equal
#      tests/golden/<bucket prefix>.json exactly (name, policy, public access block, encryption,
#      ownership, versioning). A change to a bucket changes its golden file in the same pull request.
#   2. Rules that must hold whatever the golden files say.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "111122223333"
      arn        = "arn:aws:iam::111122223333:user/reader"
      user_id    = "reader"
    }
  }
}

# The cases function's zip is built only before a real plan (tools/apply.py); see tool_gateway.tftest.hcl.
variables {
  cases_package = "tests/fixtures/package.placeholder"
  live_package  = "tests/fixtures/package.placeholder"
}

run "buckets_equal_their_golden_files" {
  command = plan

  assert {
    condition = toset(keys(output.bucket_documents)) == toset([
      for f in fileset("tests/golden", "*.json") : trimsuffix(f, ".json")
    ])
    error_message = "Every bucket needs tests/golden/<bucket prefix>.json, and every golden file needs a bucket."
  }

  assert {
    condition = alltrue([
      for key, doc in output.bucket_documents :
      fileexists("tests/golden/${key}.json") && jsonencode(doc) == jsonencode(jsondecode(file("tests/golden/${key}.json")))
    ])
    error_message = "Rendered buckets differ from their golden files: ${join(", ", [for key, doc in output.bucket_documents : key if !fileexists("tests/golden/${key}.json") || jsonencode(doc) != jsonencode(try(jsondecode(file("tests/golden/${key}.json")), null))])}. Rendered: ${jsonencode({ for key, doc in output.bucket_documents : key => doc if !fileexists("tests/golden/${key}.json") || jsonencode(doc) != jsonencode(try(jsondecode(file("tests/golden/${key}.json")), null)) })}"
  }
}

run "every_bucket_is_private_encrypted_and_tls_only" {
  command = plan

  assert {
    condition = alltrue([
      for key, doc in output.bucket_documents : alltrue(values(doc.public_access_block))
    ])
    error_message = "All four public access block settings must be true on every bucket."
  }

  assert {
    condition = alltrue([
      for key, doc in output.bucket_documents :
      doc.sse_algorithms == ["AES256"] && doc.object_ownership == "BucketOwnerEnforced" && doc.force_destroy == false
    ])
    error_message = "Every bucket uses SSE-S3, has ACLs off (BucketOwnerEnforced) and no force_destroy."
  }

  assert {
    condition = alltrue([
      for key, doc in output.bucket_documents : alltrue([for s in doc.policy.Statement : s.Effect == "Deny" && s.Principal == "*"])
    ])
    error_message = "Bucket policies hold Deny statements only: access is granted by the role policies in bootstrap/."
  }

  assert {
    condition = alltrue([
      for key, doc in output.bucket_documents : length([
        for s in doc.policy.Statement : s
        if s.Sid == "DenyInsecureTransport"
        && s.Action == "s3:*"
        && toset(s.Resource) == toset(["arn:aws:s3:::${doc.bucket}", "arn:aws:s3:::${doc.bucket}/*"])
        && s.Condition == { Bool = { "aws:SecureTransport" = "false" } }
      ]) == 1
    ])
    error_message = "Every bucket policy denies every request that does not use TLS, on the bucket and on its objects."
  }

  # "s3:*" in a Deny widens the denial; it is the only wildcard action allowed in a bucket policy.
  assert {
    condition = alltrue(flatten([
      for key, doc in output.bucket_documents : [
        for s in doc.policy.Statement : [
          for a in flatten([s.Action]) : !strcontains(a, "*") || (a == "s3:*" && s.Sid == "DenyInsecureTransport")
        ]
      ]
    ]))
    error_message = "No wildcard action in a bucket policy except s3:* in DenyInsecureTransport."
  }
}

run "evidence_bucket_takes_text_under_cases_and_live_only" {
  command = plan

  assert {
    condition = [
      for s in output.bucket_documents["rl-evidence"].policy.Statement : s.NotResource
      if s.Sid == "DenyWritesOutsideTheEvidenceKeys" && s.Action == "s3:PutObject"
      ] == [[
        "arn:aws:s3:::rl-evidence-111122223333-eu-north-1/cases/c???/*.txt",
        "arn:aws:s3:::rl-evidence-111122223333-eu-north-1/live/*.txt",
    ]]
    error_message = "The evidence bucket must refuse any object outside cases/c<NNN>/*.txt and live/*.txt."
  }

  assert {
    condition     = output.bucket_documents["rl-evidence"].versioning == "never enabled" && output.bucket_documents["rl-artifacts"].versioning == "Enabled"
    error_message = "Only the artifacts bucket is versioned."
  }
}

run "names_match_the_role_policies_in_bootstrap" {
  command = plan

  assert {
    condition     = output.evidence_bucket == "rl-evidence-111122223333-eu-north-1" && output.artifacts_bucket == "rl-artifacts-111122223333-eu-north-1"
    error_message = "Bucket names are rl-<purpose>-<account>-<region>, the pattern rl-apply may create."
  }

  # rl-tool-cases reads cases/* of exactly this bucket; both golden files use account 111122223333.
  assert {
    condition = contains(
      flatten([for s in jsondecode(file("../bootstrap/tests/golden/rl-tool-cases.json")).inline_policies["rl-tool-cases"].Statement : flatten([s.Resource])]),
      "arn:aws:s3:::${output.evidence_bucket}/cases/*"
    )
    error_message = "bootstrap/ grants rl-tool-cases another evidence bucket than the one infra/ creates."
  }

  assert {
    condition     = local.tags == { Project = "aws-reliability-lab", Repo = "project47", ManagedBy = "terraform-infra" }
    error_message = "Default tags are Project, Repo and ManagedBy = terraform-infra."
  }
}
