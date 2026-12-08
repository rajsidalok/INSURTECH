# ---------------------------------------------------------------------------
# MSK Connect: Debezium CDC from Postgres (policy admin) and MongoDB (claims) into MSK.
#
# Plugin zips (Debezium + AWS config providers) are built and uploaded to the artifacts
# bucket by scripts/build-connect-plugins.sh, which the run-layer workflow runs first.
# Database credentials never appear in connector config: the Secrets Manager config
# provider resolves ${secretsmanager:<secret-name>:<key>} at runtime.
# ---------------------------------------------------------------------------
locals {
  artifacts_bucket_arn = "arn:aws:s3:::${local.platform.artifacts_bucket}"
  plugin_key           = { for c in ["postgres", "mongodb"] : c => "connect-plugins/debezium-${c}-${var.debezium_version}.zip" }

  pg_secret    = aws_secretsmanager_secret.pg.name
  mongo_secret = try(aws_secretsmanager_secret.mongo[0].name, "")

  # Shared by both connectors.
  connector_common = {
    "tasks.max"                                 = "1"
    "key.converter"                             = "org.apache.kafka.connect.json.JsonConverter"
    "key.converter.schemas.enable"              = "false"
    "value.converter"                           = "org.apache.kafka.connect.json.JsonConverter"
    "value.converter.schemas.enable"            = "false"
    "topic.creation.default.replication.factor" = "3" # MSK Serverless requires RF 3
    "topic.creation.default.partitions"         = "3"
    "topic.creation.default.retention.ms"       = "604800000" # 7 days: room to replay
    "config.action.reload"                      = "none"      # recommended with config providers
    "heartbeat.interval.ms"                     = "10000"
    "tombstones.on.delete"                      = "true"
  }

  connectors = merge(
    {
      postgres = merge(local.connector_common, {
        "connector.class"             = "io.debezium.connector.postgresql.PostgresConnector"
        "database.hostname"           = "$${secretsmanager:${local.pg_secret}:host}"
        "database.port"               = "$${secretsmanager:${local.pg_secret}:port}"
        "database.user"               = "$${secretsmanager:${local.pg_secret}:username}"
        "database.password"           = "$${secretsmanager:${local.pg_secret}:password}"
        "database.dbname"             = "$${secretsmanager:${local.pg_secret}:dbname}"
        "database.sslmode"            = "require"
        "topic.prefix"                = "pas" # topics: pas.public.<table>
        "plugin.name"                 = "pgoutput"
        "publication.name"            = "dbz_policy_admin" # created by the migrate job
        "publication.autocreate.mode" = "disabled"
        "slot.name"                   = "dbz_policy_admin"
        "table.include.list"          = "public.brokers,public.customers,public.vehicles,public.policies,public.coverages,public.endorsements"
        "snapshot.mode"               = "initial"
        "decimal.handling.mode"       = "string" # money as "1234.56", not base64 bytes
        "time.precision.mode"         = "connect"
      })
    },
    var.enable_atlas ? {
      mongodb = merge(local.connector_common, {
        "connector.class"           = "io.debezium.connector.mongodb.MongoDbConnector"
        "mongodb.connection.string" = "$${secretsmanager:${local.mongo_secret}:uri}"
        "topic.prefix"              = "claims" # topics: claims.<db>.<collection>
        "capture.scope"             = "database"
        "capture.target"            = "claims"
        "database.include.list"     = "claims"
        "collection.include.list"   = "claims.claims"
        "capture.mode"              = "change_streams_update_full" # full document after each update
        "snapshot.mode"             = "initial"
      })
    } : {}
  )
}

resource "aws_mskconnect_custom_plugin" "debezium" {
  for_each     = local.connectors
  name         = "${local.name}-debezium-${each.key}-${replace(var.debezium_version, ".", "-")}"
  content_type = "ZIP"

  location {
    s3 {
      bucket_arn = local.artifacts_bucket_arn
      file_key   = local.plugin_key[each.key]
    }
  }
}

resource "aws_mskconnect_worker_configuration" "main" {
  name = "${local.name}-workers"
  properties_file_content = join("\n", [
    "key.converter=org.apache.kafka.connect.storage.StringConverter",
    "value.converter=org.apache.kafka.connect.storage.StringConverter",
    "config.providers=secretsmanager",
    "config.providers.secretsmanager.class=com.amazonaws.kafka.config.providers.SecretsManagerConfigProvider",
    "config.providers.secretsmanager.param.region=${var.region}",
  ])
}

# ---------------- IAM role the connectors run as ----------------
data "aws_iam_policy_document" "connect_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["kafkaconnect.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "connect" {
  name_prefix        = "${local.name}-connect-"
  assume_role_policy = data.aws_iam_policy_document.connect_assume.json
}

data "aws_iam_policy_document" "connect_secrets" {
  statement {
    actions = [
      "secretsmanager:GetResourcePolicy",
      "secretsmanager:GetSecretValue",
      "secretsmanager:DescribeSecret",
      "secretsmanager:ListSecretVersionIds",
    ]
    resources = local.db_secret_arns
  }
}

resource "aws_iam_role_policy" "connect_kafka" {
  role   = aws_iam_role.connect.id
  policy = data.aws_iam_policy_document.kafka_produce_admin.json
}

resource "aws_iam_role_policy" "connect_secrets" {
  role   = aws_iam_role.connect.id
  policy = data.aws_iam_policy_document.connect_secrets.json
}

# ---------------- The connectors ----------------
resource "aws_mskconnect_connector" "cdc" {
  for_each             = local.connectors
  name                 = "${local.name}-cdc-${each.key}"
  kafkaconnect_version = "3.7.x"

  capacity {
    provisioned_capacity {
      mcu_count    = 1 # 1 vCPU / 4 GB: plenty for this volume
      worker_count = 1 # Debezium source connectors run a single task
    }
  }

  connector_configuration = each.value

  kafka_cluster {
    apache_kafka_cluster {
      bootstrap_servers = local.msk_bootstrap
      vpc {
        security_groups = [aws_security_group.workloads.id]
        subnets         = aws_subnet.private[*].id
      }
    }
  }

  kafka_cluster_client_authentication {
    authentication_type = "IAM"
  }

  kafka_cluster_encryption_in_transit {
    encryption_type = "TLS"
  }

  plugin {
    custom_plugin {
      arn      = aws_mskconnect_custom_plugin.debezium[each.key].arn
      revision = aws_mskconnect_custom_plugin.debezium[each.key].latest_revision
    }
  }

  worker_configuration {
    arn      = aws_mskconnect_worker_configuration.main.arn
    revision = aws_mskconnect_worker_configuration.main.latest_revision
  }

  log_delivery {
    worker_log_delivery {
      cloudwatch_logs {
        enabled   = true
        log_group = local.platform.log_groups["msk-connect"]
      }
    }
  }

  service_execution_role_arn = aws_iam_role.connect.arn

  # Schemas + publication must exist before Debezium starts (see migrate in ecs.tf).
  depends_on = [
    terraform_data.migrate,
    aws_iam_role_policy.connect_kafka,
    aws_iam_role_policy.connect_secrets,
  ]
}
