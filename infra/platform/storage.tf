data "aws_caller_identity" "current" {}

locals {
  suffix = "${data.aws_caller_identity.current.account_id}-${var.region}"
}

# ---------------------------------------------------------------------------
# Data lake: bronze / silver / gold prefixes in one bucket (Iceberg tables live here)
# ---------------------------------------------------------------------------
resource "aws_s3_bucket" "lake" {
  bucket        = "${var.project}-lake-${local.suffix}"
  force_destroy = true # practice account: destroy-all must be able to empty it
}

# Artifacts: Glue scripts, Airflow DAGs, Kafka Connect plugins, Athena results
resource "aws_s3_bucket" "artifacts" {
  bucket        = "${var.project}-artifacts-${local.suffix}"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "this" {
  for_each = {
    lake      = aws_s3_bucket.lake.id
    artifacts = aws_s3_bucket.artifacts.id
  }
  bucket                  = each.value
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# SSE-S3 keeps cost at zero. In production you'd use SSE-KMS with a customer key + bucket key.
resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  for_each = {
    lake      = aws_s3_bucket.lake.id
    artifacts = aws_s3_bucket.artifacts.id
  }
  bucket = each.value
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "lake" {
  bucket = aws_s3_bucket.lake.id

  rule {
    id     = "abort-incomplete-uploads"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }

  # Raw landing files are replayable from bronze; keep the bill flat.
  rule {
    id     = "expire-landing"
    status = "Enabled"
    filter {
      prefix = "landing/"
    }
    expiration {
      days = 30
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id

  rule {
    id     = "expire-athena-results"
    status = "Enabled"
    filter {
      prefix = "athena-results/"
    }
    expiration {
      days = 7
    }
  }
}
