output "lake_bucket" {
  value = aws_s3_bucket.lake.bucket
}

output "artifacts_bucket" {
  value = aws_s3_bucket.artifacts.bucket
}

output "glue_databases" {
  value = { for k, db in aws_glue_catalog_database.layer : k => db.name }
}

output "schema_registry" {
  value = aws_glue_registry.events.registry_name
}

output "athena_workgroup" {
  value = aws_athena_workgroup.main.name
}

output "ecr_repositories" {
  value = { for k, r in aws_ecr_repository.generator : k => r.repository_url }
}

output "log_groups" {
  value = { for k, g in aws_cloudwatch_log_group.component : k => g.name }
}

output "alerts_topic_arn" {
  value = aws_sns_topic.alerts.arn
}
