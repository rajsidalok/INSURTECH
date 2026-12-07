# ---------------------------------------------------------------------------
# Policy admin database: RDS PostgreSQL with logical replication on, for Debezium CDC.
# ---------------------------------------------------------------------------
resource "random_password" "pg" {
  length  = 32
  special = false
}

resource "aws_db_subnet_group" "pg" {
  name       = "${local.name}-pg"
  subnet_ids = aws_subnet.private[*].id
}

resource "aws_db_parameter_group" "pg" {
  name        = "${local.name}-pg16-cdc"
  family      = "postgres16"
  description = "Logical replication for Debezium"

  parameter {
    name         = "rds.logical_replication" # sets wal_level=logical
    value        = "1"
    apply_method = "pending-reboot"
  }
  parameter {
    name  = "max_slot_wal_keep_size" # cap WAL retained by an idle slot so disk can't fill up
    value = "2048"
  }
}

resource "aws_db_instance" "pg" {
  identifier     = "${local.name}-policy-admin"
  engine         = "postgres"
  engine_version = "16"
  instance_class = "db.t4g.micro"

  allocated_storage = 20
  storage_type      = "gp3"
  storage_encrypted = true

  db_name  = "policyadmin"
  username = "pas_admin"
  password = random_password.pg.result

  db_subnet_group_name   = aws_db_subnet_group.pg.name
  vpc_security_group_ids = [aws_security_group.postgres.id]
  parameter_group_name   = aws_db_parameter_group.pg.name
  publicly_accessible    = false
  multi_az               = false

  # Throwaway per-run database. One day of automated backups is kept on because logical
  # replication slots on RDS are only reliable with backups enabled.
  backup_retention_period    = 1
  skip_final_snapshot        = true
  deletion_protection        = false
  apply_immediately          = true
  auto_minor_version_upgrade = true

  performance_insights_enabled = false
}

# Connection details in one secret, read by generators (and later the Debezium connector).
resource "aws_secretsmanager_secret" "pg" {
  name_prefix             = "${local.name}/policy-admin-db-"
  recovery_window_in_days = 0 # delete immediately on destroy so the next run can recreate it
}

resource "aws_secretsmanager_secret_version" "pg" {
  secret_id = aws_secretsmanager_secret.pg.id
  secret_string = jsonencode({
    engine   = "postgres"
    host     = aws_db_instance.pg.address
    port     = aws_db_instance.pg.port
    dbname   = aws_db_instance.pg.db_name
    username = aws_db_instance.pg.username
    password = random_password.pg.result
  })
}
