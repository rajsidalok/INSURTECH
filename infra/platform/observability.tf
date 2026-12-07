# ---------------------------------------------------------------------------
# Log groups live in the persistent layer so logs survive after each run is torn down.
# Run-layer resources are configured to write into these.
# ---------------------------------------------------------------------------
locals {
  log_groups = [
    "generators",    # ECS Fargate source simulators
    "lambda",        # hot-path consumers, webhook receiver
    "msk-connect",   # Debezium / MongoDB CDC connectors
    "api-gateway",   # payment webhook access logs
    "glue-streaming" # custom application logs from streaming jobs
  ]
}

resource "aws_cloudwatch_log_group" "component" {
  for_each          = toset(local.log_groups)
  name              = "/${var.project}/${each.key}"
  retention_in_days = var.log_retention_days
}

# ---------------------------------------------------------------------------
# Alerts topic: ops alarms + fraud alerts go to email
# ---------------------------------------------------------------------------
resource "aws_sns_topic" "alerts" {
  name = "${var.project}-alerts"
}

resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# ---------------------------------------------------------------------------
# Resource group: one console page listing every resource tagged project=insurtech
# (Console > Resource Groups & Tag Editor > insurtech-all)
# ---------------------------------------------------------------------------
resource "aws_resourcegroups_group" "all" {
  name        = "${var.project}-all"
  description = "Every resource in the ${var.project} practice platform"

  resource_query {
    query = jsonencode({
      ResourceTypeFilters = ["AWS::AllSupported"]
      TagFilters          = [{ Key = "project", Values = [var.project] }]
    })
  }
}

resource "aws_resourcegroups_group" "run" {
  name        = "${var.project}-run"
  description = "Resources of the current end-to-end run (should be empty when idle)"

  resource_query {
    query = jsonencode({
      ResourceTypeFilters = ["AWS::AllSupported"]
      TagFilters = [
        { Key = "project", Values = [var.project] },
        { Key = "layer", Values = ["run"] }
      ]
    })
  }
}
