# INSURTECH: real-time insurance data platform on AWS

An end-to-end, production-style data engineering project for a motor insurer. It covers:
- **Sources:** policies (Postgres CDC), claims (MongoDB CDC), telematics and payments (Kinesis), and broker bordereaux (batch)
- **Hot path:** a sub-second fraud and lapse path
- **Lakehouse:** an Iceberg lakehouse built with Glue Streaming and Glue batch
- **Orchestration:** Airflow (MWAA Serverless)

Everything is deployed from GitHub Actions. Nothing runs on a laptop.

See **[docs/architecture.md](docs/architecture.md)** for the design, the streaming concepts covered, latency targets and costs.

## Stack

Kinesis Data Streams · Firehose · Amazon MSK Serverless · MSK Connect (Debezium) · RDS PostgreSQL · MongoDB Atlas · Lambda · DynamoDB · AWS Glue (Streaming, batch, Data Quality, Catalog, Schema Registry) · Apache Iceberg · Athena · MWAA Serverless (Airflow 3) · ECS Fargate · API Gateway · CloudWatch · Terraform · GitHub Actions (OIDC)

## Getting started

### 0. Prerequisites
- An AWS account on the **Paid plan**. New "Free plan" accounts block Kinesis, Firehose and MSK. Your sign-up credits still apply.
- This repo, with GitHub Actions enabled.
- If CloudShell says "account verification is in progress", wait for AWS to finish verifying the new account. This can take up to 2 days.

### 1. Bootstrap AWS (once, about 5 minutes, in the browser)
Open **AWS CloudShell** (the `>_` icon in the console header) in your account's region and run it. New-style AWS accounts are pinned to one region based on your contact address, which is `ap-southeast-2` (Sydney) for India. You can check yours in [AWS Settings](https://settings.aws.com) → Project → Additional info.

```bash
curl -sSLO https://raw.githubusercontent.com/rajsidalok/INSURTECH/main/bootstrap/bootstrap.sh
bash bootstrap.sh you@example.com
```

It creates the Terraform state bucket, the GitHub OIDC deploy role and a $100 budget with email alerts. At the end it prints four values.

### 2. Add GitHub repository variables
Go to Settings → Secrets and variables → Actions → **Variables** and add `AWS_ROLE_ARN`, `AWS_REGION`, `TF_STATE_BUCKET` and `ALERT_EMAIL` with the values printed by the bootstrap. These are not secrets, and no AWS keys are stored anywhere.

### 3. Deploy the platform layer
Go to Actions → **deploy-platform** → Run workflow. Confirm the SNS email you receive.

### 4. Connect MongoDB Atlas (once, free)
1. Create a free account at [cloud.mongodb.com](https://cloud.mongodb.com). No card is needed for the free cluster.
2. Go to **Organization → Settings** and copy the **Organization ID**.
3. Go to **Organization → Access Manager → Applications → Service Accounts → Create**. Give it the role **Organization Project Creator**, then copy the client ID and secret.
4. In GitHub, add:
   - Variable `ATLAS_ORG_ID`
   - Secrets (Secrets tab) `ATLAS_CLIENT_ID` and `ATLAS_CLIENT_SECRET`

Each run creates its own Atlas project and free cluster in the same region and deletes them afterwards. Only the run's NAT IP is allowed to connect. Without these settings, the run layer simply skips MongoDB and the claims generator.

### 5. Start and stop the sources
Go to Actions → **run-layer** → `apply`. This takes about 15 minutes, mostly RDS and Atlas provisioning. It brings up the VPC, RDS Postgres, the Atlas cluster and the five generators on Fargate. Run `destroy` when you're done. The cost-sweeper also destroys it after 3 hours.

### 6. Run end to end *(Phase 6)*
Actions → **run-e2e** → choose a duration. It builds, deploys, runs, reports, and destroys automatically.

## Workflows

| Workflow | Trigger | What it does |
|---|---|---|
| `ci` | PRs, pushes to main | fmt/validate/shellcheck, plus `terraform plan` once bootstrapped |
| `deploy-platform` | manual | Creates/updates the persistent layer |
| `generators` | PRs/pushes touching `generators/` | Lint, unit and integration tests (real Postgres + MongoDB), image build; pushes to ECR on main |
| `run-layer` | manual (`apply` / `destroy`) | Per-run infrastructure: VPC, RDS, Atlas, Fargate generators |
| `run-e2e` | manual *(Phase 6)* | Spins up the run layer, runs the generators for N hours, posts a report, tears down |
| `destroy-all` | manual (type `destroy`) | Destroys the run and platform layers |
| `cost-sweeper` | hourly + manual | Destroys runs older than 3 h and reports leftover billable resources |

## Where to look in the AWS console

| What | Where |
|---|---|
| Everything in the project | Resource Groups → `insurtech-all` |
| What is running right now | Resource Groups → `insurtech-run` (empty when idle) |
| Logs | CloudWatch → Log groups → `/insurtech/*` (generators log stats every minute) |
| Generators running | ECS → Clusters → `insurtech` → Services |
| Policy database | RDS → `insurtech-policy-admin` (credentials in Secrets Manager `insurtech/policy-admin-db-*`) |
| Claims database | Atlas → project `insurtech-run` → Browse Collections |
| Tables | Glue → Data Catalog → `insurtech_bronze/silver/gold` |
| Queries | Athena → workgroup `insurtech` |
| Spend | Billing → Budgets → `insurtech-monthly` |

## Build phases

- [x] **0. Foundation:** bootstrap, Terraform platform layer, CI/CD, cost guardrails
- [x] **1. Sources:** RDS Postgres, MongoDB Atlas, generators on Fargate with chaos settings
- [ ] **2. Kafka:** MSK Serverless + Debezium CDC for Postgres and MongoDB
- [ ] **3. Kinesis hot path:** telematics + payments webhooks, Lambda rules, DynamoDB, SNS, DLQ
- [ ] **4. Stateful streaming:** Glue Streaming into Iceberg bronze/silver (watermarks, windows, joins, dedup)
- [ ] **5. Batch + orchestration:** bordereaux, gold models, Data Quality, MWAA Serverless DAGs
- [ ] **6. Observability + `run-e2e`:** dashboard, latency benchmark, correctness check, auto teardown

## Repo layout

```
bootstrap/          one-time CloudShell script
infra/platform/     persistent Terraform layer
infra/run/          per-run Terraform layer (phases 1–6)
generators/         source simulators (one image, five systems)
.github/workflows/  CI/CD and cost guardrails
docs/               architecture and decisions
```
