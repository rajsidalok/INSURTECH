# ---------------------------------------------------------------------------
# Amazon MSK Serverless: CDC and domain-event topics. IAM authentication only (port 9098).
# Billed per cluster-hour + partition-hour + GB in/out, so it lives in the run layer.
# ---------------------------------------------------------------------------
resource "aws_security_group" "msk" {
  name        = "${local.name}-msk"
  description = "MSK Serverless brokers"
  vpc_id      = aws_vpc.main.id

  ingress {
    description     = "Kafka (SASL/IAM over TLS) from workloads"
    from_port       = 9098
    to_port         = 9098
    protocol        = "tcp"
    security_groups = [aws_security_group.workloads.id]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_msk_serverless_cluster" "main" {
  cluster_name = local.name

  vpc_config {
    subnet_ids         = aws_subnet.private[*].id
    security_group_ids = [aws_security_group.msk.id]
  }

  client_authentication {
    sasl {
      iam {
        enabled = true
      }
    }
  }
}

data "aws_msk_bootstrap_brokers" "main" {
  cluster_arn = aws_msk_serverless_cluster.main.arn
}

locals {
  msk_bootstrap = data.aws_msk_bootstrap_brokers.main.bootstrap_brokers_sasl_iam

  # IAM resource ARNs for Kafka data-plane permissions on this cluster:
  #   cluster/<name>/<uuid>  ->  topic/<name>/<uuid>/*  and  group/<name>/<uuid>/*
  msk_cluster_arn = aws_msk_serverless_cluster.main.arn
  msk_topic_arn   = "${replace(local.msk_cluster_arn, ":cluster/", ":topic/")}/*"
  msk_group_arn   = "${replace(local.msk_cluster_arn, ":cluster/", ":group/")}/*"
}

# Reusable policy documents for Kafka clients.
data "aws_iam_policy_document" "kafka_produce_admin" {
  statement {
    sid       = "Cluster"
    actions   = ["kafka-cluster:Connect", "kafka-cluster:DescribeCluster"]
    resources = [local.msk_cluster_arn]
  }
  statement {
    sid = "Topics"
    actions = [
      "kafka-cluster:CreateTopic",
      "kafka-cluster:DescribeTopic",
      "kafka-cluster:DescribeTopicDynamicConfiguration",
      "kafka-cluster:AlterTopic",
      "kafka-cluster:WriteData",
      "kafka-cluster:ReadData",
    ]
    resources = [local.msk_topic_arn]
  }
  statement {
    sid       = "Groups"
    actions   = ["kafka-cluster:AlterGroup", "kafka-cluster:DescribeGroup"]
    resources = [local.msk_group_arn]
  }
}

data "aws_iam_policy_document" "kafka_consume" {
  statement {
    sid       = "Cluster"
    actions   = ["kafka-cluster:Connect", "kafka-cluster:DescribeCluster"]
    resources = [local.msk_cluster_arn]
  }
  statement {
    sid       = "Topics"
    actions   = ["kafka-cluster:DescribeTopic", "kafka-cluster:ReadData"]
    resources = [local.msk_topic_arn]
  }
  statement {
    sid       = "Groups"
    actions   = ["kafka-cluster:AlterGroup", "kafka-cluster:DescribeGroup"]
    resources = [local.msk_group_arn]
  }
}
