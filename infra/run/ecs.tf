# ---------------------------------------------------------------------------
# Source simulators on ECS Fargate: one service per generator, 0.25 vCPU / 0.5 GB each.
# ---------------------------------------------------------------------------
resource "aws_ecs_cluster" "main" {
  name = local.name
  setting {
    name  = "containerInsights"
    value = "disabled" # enhanced metrics cost extra; CloudWatch logs are enough here
  }
}

resource "aws_ecs_cluster_capacity_providers" "main" {
  cluster_name       = aws_ecs_cluster.main.name
  capacity_providers = ["FARGATE", "FARGATE_SPOT"]
}

# Started-at marker: the hourly cost-sweeper destroys runs older than 3 hours.
resource "time_static" "run_started" {}

resource "aws_ssm_parameter" "run_started_at" {
  name  = "/${local.name}/run/started_at"
  type  = "String"
  value = tostring(time_static.run_started.unix)
}

resource "aws_ssm_parameter" "chaos" {
  name  = "/${local.name}/chaos"
  type  = "String"
  value = jsonencode(var.chaos)
}

# ---------------- IAM ----------------
data "aws_iam_policy_document" "ecs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

locals {
  db_secret_arns = compact([aws_secretsmanager_secret.pg.arn, try(aws_secretsmanager_secret.mongo[0].arn, "")])
}

# Execution role: what ECS itself needs to start the container.
resource "aws_iam_role" "ecs_execution" {
  name_prefix        = "${local.name}-ecs-exec-"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy_attachment" "ecs_execution" {
  role       = aws_iam_role.ecs_execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

# Task role: what the generator code may do (least privilege).
resource "aws_iam_role" "generator_task" {
  name_prefix        = "${local.name}-gen-task-"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

data "aws_iam_policy_document" "generator_task" {
  statement {
    sid       = "ReadDbSecrets"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = local.db_secret_arns
  }
  statement {
    sid       = "ReadChaosSettings"
    actions   = ["ssm:GetParameter"]
    resources = [aws_ssm_parameter.chaos.arn]
  }
  statement {
    sid       = "WriteBordereauxLanding"
    actions   = ["s3:PutObject"]
    resources = ["arn:aws:s3:::${local.platform.lake_bucket}/landing/*"]
  }
}

resource "aws_iam_role_policy" "generator_task" {
  role   = aws_iam_role.generator_task.id
  policy = data.aws_iam_policy_document.generator_task.json
}

# ---------------- Task definitions + services ----------------
locals {
  # Generators that need MongoDB are skipped when Atlas is disabled.
  needs_mongo = toset(["claims-app"])
  enabled_generators = {
    for name, g in var.generators : name => g
    if g.enabled && (var.enable_atlas || !contains(local.needs_mongo, name))
  }

  base_env = {
    PG_SECRET_ARN   = aws_secretsmanager_secret.pg.arn
    CHAOS_SSM_PARAM = aws_ssm_parameter.chaos.name
    LOG_EVERY_S     = "60"
  }
  mongo_env = var.enable_atlas ? { MONGO_SECRET_ARN = aws_secretsmanager_secret.mongo[0].arn } : {}
  extra_env = {
    bordereaux = {
      LANDING_URI         = "s3://${local.platform.lake_bucket}/landing"
      BORDEREAUX_PERIOD_S = tostring(var.bordereaux_period_s)
    }
    # Phase 3 adds KINESIS_STREAM (telematics) and WEBHOOK_URL (payment-gateway).
    # Until then both print events to their CloudWatch log stream.
  }
}

resource "aws_ecs_task_definition" "generator" {
  for_each                 = local.enabled_generators
  family                   = "${local.name}-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.ecs_execution.arn
  task_role_arn            = aws_iam_role.generator_task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([{
    name      = each.key
    image     = "${local.platform.ecr_repositories[each.key]}:${var.image_tag}"
    essential = true
    command   = [each.key]
    environment = [
      for k, v in merge(
        local.base_env,
        local.mongo_env,
        { GENERATOR = each.key, RATE_PER_S = tostring(each.value.rate_per_s) },
        lookup(local.extra_env, each.key, {}),
      ) : { name = k, value = v }
    ]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = local.platform.log_groups["generators"]
        awslogs-region        = var.region
        awslogs-stream-prefix = each.key
      }
    }
    stopTimeout = 30 # let the chaos buffer drain on SIGTERM
  }])
}

resource "aws_ecs_service" "generator" {
  for_each        = local.enabled_generators
  name            = each.key
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.generator[each.key].arn
  desired_count   = 1

  capacity_provider_strategy {
    capacity_provider = "FARGATE"
    weight            = 1
  }

  network_configuration {
    subnets          = aws_subnet.private[*].id
    security_groups  = [aws_security_group.workloads.id]
    assign_public_ip = false
  }

  # Readers crash-loop until policy-admin has seeded data; ECS restarts them. Fine for a sim,
  # but avoid tearing down the deployment because of it.
  deployment_circuit_breaker {
    enable   = false
    rollback = false
  }

  depends_on = [terraform_data.migrate]
}

# ---------------------------------------------------------------------------
# Migration job: one ECS task that creates schemas, the Debezium publication and the
# MongoDB collection, then exits. Runs before the generators and the CDC connectors.
# ---------------------------------------------------------------------------
resource "aws_ecs_task_definition" "migrate" {
  family                   = "${local.name}-migrate"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.ecs_execution.arn
  task_role_arn            = aws_iam_role.generator_task.arn

  container_definitions = jsonencode([{
    name        = "migrate"
    image       = "${local.platform.ecr_repositories["policy-admin"]}:${var.image_tag}"
    essential   = true
    command     = ["migrate"]
    environment = [for k, v in merge(local.base_env, local.mongo_env) : { name = k, value = v }]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = local.platform.log_groups["generators"]
        awslogs-region        = var.region
        awslogs-stream-prefix = "migrate"
      }
    }
  }])
}

resource "terraform_data" "migrate" {
  triggers_replace = [aws_ecs_task_definition.migrate.revision, aws_db_instance.pg.id]

  provisioner "local-exec" {
    interpreter = ["/bin/bash", "-c"]
    environment = {
      CLUSTER = aws_ecs_cluster.main.name
      TASKDEF = aws_ecs_task_definition.migrate.arn
      SUBNETS = join(",", aws_subnet.private[*].id)
      SG      = aws_security_group.workloads.id
      REGION  = var.region
    }
    command = <<-EOT
      set -euo pipefail
      arn=$(aws ecs run-task --region "$REGION" --cluster "$CLUSTER" --task-definition "$TASKDEF" \
        --launch-type FARGATE \
        --network-configuration "awsvpcConfiguration={subnets=[$SUBNETS],securityGroups=[$SG],assignPublicIp=DISABLED}" \
        --query 'tasks[0].taskArn' --output text)
      echo "migrate task: $arn"
      aws ecs wait tasks-stopped --region "$REGION" --cluster "$CLUSTER" --tasks "$arn"
      code=$(aws ecs describe-tasks --region "$REGION" --cluster "$CLUSTER" --tasks "$arn" \
        --query 'tasks[0].containers[0].exitCode' --output text)
      echo "migrate exit code: $code"
      test "$code" = "0"
    EOT
  }

  depends_on = [
    aws_nat_gateway.main,
    aws_route_table_association.private,
    aws_secretsmanager_secret_version.pg,
    aws_secretsmanager_secret_version.mongo,
    mongodbatlas_project_ip_access_list.nat,
    aws_iam_role_policy.generator_task,
  ]
}

# ---------------------------------------------------------------------------
# CDC monitor: tails pas.* and claims.* topics, logs counts + CDC lag as CloudWatch metrics.
# ---------------------------------------------------------------------------
resource "aws_iam_role" "cdc_monitor" {
  name_prefix        = "${local.name}-cdc-mon-"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy" "cdc_monitor" {
  role   = aws_iam_role.cdc_monitor.id
  policy = data.aws_iam_policy_document.kafka_consume.json
}

resource "aws_ecs_task_definition" "cdc_monitor" {
  count                    = var.enable_cdc_monitor ? 1 : 0
  family                   = "${local.name}-cdc-monitor"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.ecs_execution.arn
  task_role_arn            = aws_iam_role.cdc_monitor.arn

  container_definitions = jsonencode([{
    name      = "cdc-monitor"
    image     = "${local.platform.ecr_repositories["policy-admin"]}:${var.image_tag}"
    essential = true
    command   = ["cdc-monitor"]
    environment = [
      { name = "KAFKA_BOOTSTRAP_SERVERS", value = local.msk_bootstrap },
      { name = "KAFKA_TOPIC_REGEX", value = "^(pas|claims)\\..*" },
      { name = "LOG_EVERY_S", value = "30" },
    ]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = local.platform.log_groups["generators"]
        awslogs-region        = var.region
        awslogs-stream-prefix = "cdc-monitor"
      }
    }
  }])
}

resource "aws_ecs_service" "cdc_monitor" {
  count           = var.enable_cdc_monitor ? 1 : 0
  name            = "cdc-monitor"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.cdc_monitor[0].arn
  desired_count   = 1
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = aws_subnet.private[*].id
    security_groups  = [aws_security_group.workloads.id]
    assign_public_ip = false
  }

  depends_on = [aws_iam_role_policy.cdc_monitor, aws_mskconnect_connector.cdc]
}
