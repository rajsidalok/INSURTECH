# Architecture

A production-style data platform for a motor insurer, built on AWS for practice. It runs end to end for 1–2 hours at a time and stays inside a $100 credit budget.

## Business domain

| Domain | What it is | Why data engineering cares |
|---|---|---|
| Policy lifecycle | quote → bind → endorse → renew → cancel | System of record, CDC, slowly changing history (SCD2) |
| Claims | FNOL (first notice of loss), adjuster updates, reserves, payouts | Document-shaped, long-lived, heavily audited |
| Telematics | Car pings, harsh braking, speeding | High volume, out of order, late arriving |
| Payments | Premium collection, refunds, claim payouts, chargebacks | Real time, money, fraud and lapse signals |
| Broker bordereaux | Periodic files from brokers/MGAs listing sold policies, premium, commission | Messy batch, schema mapping, reconciliation |

## Sources

| # | Source | Simulated system | Transport | Mode |
|---|---|---|---|---|
| 1 | Policy admin | RDS PostgreSQL (`customers`, `policies`, `vehicles`, `coverages`, `endorsements`) | Debezium CDC on MSK Connect → MSK `pas.*` | Streaming (CDC) |
| 2 | Claims app | MongoDB Atlas (nested claim documents) | MongoDB CDC (change streams) on MSK Connect → MSK `claims.*` | Streaming (CDC) |
| 3 | Telematics | Device simulator | Kinesis `telematics` (optionally via IoT Core MQTT) | Streaming |
| 4 | Payment gateway | Webhook simulator | API Gateway → Lambda (signature check) → Kinesis `payments` | Streaming |
| 5 | Broker bordereaux | Per-broker CSV/Excel files, different layouts | S3 `landing/bordereaux/` | Batch |
| 6 | Reference data | Vehicle values, postcode risk, repair shops | S3 `landing/reference/` | Batch |

The generators are Python containers on ECS Fargate. They write to Postgres/Mongo the way an application would, so CDC is real. **Chaos settings** (SSM Parameter Store) control the out-of-order %, max delay, duplicate %, late files, and fraud %.

**Why Kinesis and Kafka both exist:** Kinesis handles external-facing event ingestion (devices, partner webhooks) and plugs natively into IoT Core, API Gateway, Firehose and Lambda. Kafka (MSK) handles internal database CDC and domain events, where the Debezium/Kafka Connect ecosystem lives.

## High-level design

```mermaid
flowchart LR
  subgraph Sources["Sources (ECS Fargate generators)"]
    PG[(RDS Postgres\npolicy admin)]
    MG[(MongoDB Atlas\nclaims)]
    TD[Telematics devices]
    PGW[Payment gateway\nwebhooks]
    BX[Bordereaux files]
  end

  PG -- Debezium --> MSK[[MSK Serverless]]
  MG -- CDC connector --> MSK
  TD --> KT[[Kinesis: telematics]]
  PGW --> APIGW[API Gateway] --> LW[Lambda] --> KP[[Kinesis: payments]]
  BX --> LAND[(S3 landing)]

  subgraph Hot["Hot path (< 1–3 s)"]
    LR[Lambda rules] --> DDB[(DynamoDB\nlive state + alerts)]
    LR --> SNS[SNS alerts]
    LR -. failures .-> DLQ[SQS DLQ]
  end
  MSK --> LR
  KT --> LR
  KP --> LR

  subgraph Lake["Lakehouse (S3 + Iceberg)"]
    BR[(bronze)] --> SI[(silver)] --> GO[(gold)]
  end
  KT --> FH[Firehose] --> BR
  KP --> FH
  MSK --> GS[Glue Streaming\nSpark 3.5, stateful]
  KT --> GS
  KP --> GS
  GS --> SI
  LAND --> GB[Glue batch]
  GB --> SI
  GB --> GO

  AF[MWAA Serverless\nAirflow 3] --> GB
  GO --> ATH[Athena]
```

### Components

| Component | Role | Production pattern it teaches |
|---|---|---|
| MSK Serverless | CDC + domain event topics | Partitions, consumer groups, offsets, compaction |
| MSK Connect | Debezium 2.7 Postgres (pgoutput) + MongoDB (change streams) connectors, secrets through the Secrets Manager config provider | Log-based CDC, snapshot + streaming, schema changes |
| Kinesis Data Streams | Telematics and payments ingestion | Shards, partition keys, enhanced fan-out, resharding |
| Lambda | Webhook receiver, simple per-event fraud rules | Event source mappings, batching, bisect-on-error, DLQ |
| DynamoDB | Live policy state, last vehicle position, alerts | Millisecond lookups, conditional writes for idempotency |
| Glue Streaming (Spark) | Stateful, event-time processing into Iceberg silver | Watermarks, windows, joins, state store, checkpoints |
| Firehose | Raw stream → S3 bronze | Buffering, partitioning, cheap durable landing |
| Glue batch | Bordereaux, reference, gold models, late-data merge | Incremental loads, SCD2, Iceberg MERGE |
| Glue Data Quality | Rules on silver/gold | DQ gates in pipelines |
| Glue Catalog + Schema Registry | Tables and event contracts | Schema evolution, compatibility |
| MWAA Serverless (Airflow 3) | Batch orchestration | DAGs, sensors, retries, backfills |
| Athena | SQL on the lake | Serving analysts and actuaries |
| CloudWatch | Dashboards, logs, alarms | Lag, latency, error budgets |

## Streaming concerns covered

| Concept | Where it happens | How it is handled |
|---|---|---|
| Out-of-order | Devices buffer in tunnels; webhooks arrive "captured" before "authorized" | Event-time processing, per-key ordering, order-tolerant state machines |
| Late data | Device uploads hours late; claims reported days after loss; late bordereaux | Watermarks + allowed lateness; too-late events → `late_events` → Iceberg MERGE in batch |
| Duplicates | Producer retries, webhook retries, connector restarts | Idempotency keys, `dropDuplicatesWithinWatermark`, DynamoDB conditional writes |
| Windows | Trip scoring (session), failed payments in 24h (sliding), claims per hour (tumbling) | Spark state store, checkpoints in S3 |
| Joins | FNOL ⋈ telematics near the loss time (interval join); payment ⋈ policy state (temporal join) | Watermarked stream-stream joins; CDC-maintained policy table |
| Stateful patterns | One bank account paid for several claimants; lapse after grace period | `applyInPandasWithState` with timeouts |
| Exactly-once / replay | Crash mid-run, reprocess a day | Checkpoints, offset/sequence replay, idempotent MERGE |
| Schema evolution | Column added to Postgres/Mongo during a run | Schema Registry compatibility, Debezium schema events |
| Backpressure | Telematics rate pushed past 1 shard | Throttling, `IteratorAge` alarms, resharding |

Each run ends with a **correctness check**: streaming results are compared with a batch recompute over the same data.

## Latency targets (honest)

| Path | Target |
|---|---|
| Telematics/payment event → fraud alert | ~200 ms – 1 s |
| DB commit → CDC → alert | ~1 – 3 s |
| Event → silver Iceberg table | ~1 – 2 min |
| Gold models | minutes (scheduled) |

"Sub-millisecond" applies to in-memory or DynamoDB lookups inside a service, not to end-to-end pipelines through Kinesis, Kafka or Glue.

## CDC topics (Phase 2)

| Topic | Source | Key | Value |
|---|---|---|---|
| `pas.public.customers`, `.vehicles`, `.policies`, `.coverages`, `.endorsements`, `.brokers` | RDS Postgres via Debezium (pgoutput) | Primary key (JSON) | Debezium envelope: `before`, `after`, `op` (c/u/d/r), `source{ts_ms, lsn, txId, table}`, `ts_ms` |
| `claims.claims.claims` | MongoDB Atlas via Debezium (change streams, full document on update) | `{"id": "<_id>"}` | Envelope with `after` as an extended-JSON string |
| `__debezium-heartbeat.pas`, `__debezium-heartbeat.claims` | Heartbeats every 10 s | — | Keeps the replication slot moving when tables are quiet |

All topics use JSON without embedded schemas, replication factor 3, 3 partitions and 7-day retention. A one-off `migrate` ECS task creates the schemas and the publication before the connectors start. The `cdc-monitor` service reports CDC lag (source commit to read).

## Infrastructure layout

| Layer | Contents | Lifetime | Idle cost |
|---|---|---|---|
| bootstrap | State bucket, GitHub OIDC role, budget | Once, via CloudShell | ~$0 |
| `infra/platform` | Lake/artifact buckets, Glue DBs, schema registry, Athena, ECR, log groups, SNS, resource groups | Kept | ~$0–1/month |
| `infra/run` | VPC + NAT, MSK, MSK Connect, RDS, Kinesis, Firehose, Lambda, Glue streaming, Fargate | Created per run, destroyed after | $0 |

## Cost per end-to-end run (2 h running + ~1 h setup/teardown)

These are estimates from us-east-1 list prices. The account runs in ap-southeast-2 (Sydney), which is roughly 10–25% higher, so expect about $9–12 per run.

| Item | Estimate |
|---|---|
| MSK Serverless | ~$2.7 |
| Glue Streaming (~3 DPU) | ~$2.6 |
| MSK Connect (2 × 1 MCU) | ~$0.7 |
| Glue batch + Data Quality | ~$0.5 |
| NAT + public IPs | ~$0.3 |
| Fargate, RDS micro, Kinesis ×2, Firehose, API Gateway | ~$0.7 |
| Lambda, DynamoDB, SNS/SQS, MWAA Serverless, Athena, S3, CloudWatch | <$0.5 |
| MongoDB Atlas free cluster | $0 |
| **Total** | **~$8–10** |

Guardrails: AWS Budget alerts (10/25/50/75% + forecast), the hourly `cost-sweeper` workflow (destroys runs older than 3 h and reports leftovers), cost tags on everything, and an Athena per-query scan cap.

## Security

This is a practice account, so the GitHub deploy role has `AdministratorAccess`, but only this repo's workflows can assume it, through OIDC with no stored keys. In a company you would use:
- A scoped deploy policy plus a permissions boundary
- Separate plan/apply roles and protected environments
- SSE-KMS with customer keys
- Lake Formation column-level grants on PII
- PrivateLink to MongoDB Atlas (paid tier)
