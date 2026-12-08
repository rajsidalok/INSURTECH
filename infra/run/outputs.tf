output "vpc_id" {
  value = aws_vpc.main.id
}

output "private_subnet_ids" {
  value = aws_subnet.private[*].id
}

output "workloads_security_group_id" {
  value = aws_security_group.workloads.id
}

output "nat_public_ip" {
  value = aws_eip.nat.public_ip
}

output "postgres_endpoint" {
  value = aws_db_instance.pg.address
}

output "postgres_secret_arn" {
  value = aws_secretsmanager_secret.pg.arn
}

output "mongo_secret_arn" {
  value = try(aws_secretsmanager_secret.mongo[0].arn, null)
}

output "atlas_cluster" {
  value = try(mongodbatlas_advanced_cluster.claims[0].name, null)
}

output "ecs_cluster" {
  value = aws_ecs_cluster.main.name
}

output "generators_running" {
  value = sort(keys(local.enabled_generators))
}

output "msk_cluster_arn" {
  value = aws_msk_serverless_cluster.main.arn
}

output "msk_bootstrap_brokers_iam" {
  value = local.msk_bootstrap
}

output "cdc_connectors" {
  value = { for k, c in aws_mskconnect_connector.cdc : k => c.name }
}
