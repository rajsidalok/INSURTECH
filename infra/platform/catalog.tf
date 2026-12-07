# ---------------------------------------------------------------------------
# Glue Data Catalog: one database per medallion layer
# ---------------------------------------------------------------------------
locals {
  layers = ["bronze", "silver", "gold"]
}

resource "aws_glue_catalog_database" "layer" {
  for_each     = toset(local.layers)
  name         = "${var.project}_${each.key}"
  description  = "${title(each.key)} layer of the ${var.project} lakehouse"
  location_uri = "s3://${aws_s3_bucket.lake.bucket}/${each.key}/"
}

# Schema registry for Kafka/Kinesis event contracts (Avro/JSON). Free.
resource "aws_glue_registry" "events" {
  registry_name = "${var.project}-events"
  description   = "Event schemas for CDC topics and Kinesis streams"
}

# ---------------------------------------------------------------------------
# Athena workgroup with a per-query scan cap as a cost guardrail
# ---------------------------------------------------------------------------
resource "aws_athena_workgroup" "main" {
  name          = var.project
  force_destroy = true

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = 1073741824 # 1 GB, about $0.005

    engine_version {
      selected_engine_version = "Athena engine version 3"
    }

    result_configuration {
      output_location = "s3://${aws_s3_bucket.artifacts.bucket}/athena-results/"
      encryption_configuration {
        encryption_option = "SSE_S3"
      }
    }
  }
}
