# The lab's resources, applied by the owner as rl-apply (PLAN.md, decisions I1 and T1). Phase A3:
# the two buckets (this file). Phase A5: the cases instance of module tool-gateway (gateways.tf).
# Session B: the kill switch and the evidence document (live.tf, B2), the policy engine and its
# policies (policy_engine.tf, B3) and the live instance (gateways.tf, B3).
#
# No account ID is in Git: names that need it take it from the caller identity. The bucket names
# follow the pattern rl-*-<account>-<region>, which is all that rl-apply may create.

data "aws_caller_identity" "current" {}

locals {
  partition  = "aws"
  account_id = data.aws_caller_identity.current.account_id

  tags = {
    Project   = var.project_tag
    Repo      = "project46"
    ManagedBy = "terraform-infra"
  }

  # Key: the bucket's name prefix, which also names its policy template and its golden file.
  #   rl-evidence   cases/c<NNN>/<profile>.txt from tools/upload_evidence.py (read by rl-tool-cases),
  #                 live/<sha256>.txt from the live tool (Session B). Text only, by bucket policy.
  #   rl-artifacts  build and test output kept by version.
  buckets = {
    "rl-evidence"  = { versioned = false }
    "rl-artifacts" = { versioned = true }
  }
  bucket_names = { for key, _ in local.buckets : key => "${key}-${local.account_id}-${var.region}" }
}

resource "aws_s3_bucket" "this" {
  for_each = local.buckets

  bucket = local.bucket_names[each.key]
  # An apply never deletes a bucket that still holds objects.
  force_destroy = false
}

resource "aws_s3_bucket_public_access_block" "this" {
  for_each = local.buckets

  bucket                  = aws_s3_bucket.this[each.key].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "this" {
  for_each = local.buckets

  bucket = aws_s3_bucket.this[each.key].id
  rule {
    object_ownership = "BucketOwnerEnforced" # ACLs off
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  for_each = local.buckets

  bucket = aws_s3_bucket.this[each.key].id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256" # SSE-S3
    }
  }
}

resource "aws_s3_bucket_versioning" "this" {
  for_each = { for key, b in local.buckets : key => b if b.versioned }

  bucket = aws_s3_bucket.this[each.key].id
  versioning_configuration {
    status = "Enabled"
  }
}

# Deny statements only. The bucket name comes from the locals, not from the resource, so the plan
# (and the golden file test) sees the whole document.
resource "aws_s3_bucket_policy" "this" {
  for_each = local.buckets

  bucket = aws_s3_bucket.this[each.key].id
  policy = templatefile("${path.module}/policies/${each.key}.json.tftpl", {
    partition = local.partition
    bucket    = local.bucket_names[each.key]
  })

  depends_on = [aws_s3_bucket_public_access_block.this]
}
