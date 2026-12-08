# Source simulators

There is one Python package and one Docker image. Set `GENERATOR` (or pass the name as an argument) to choose which upstream system it simulates.

| Generator | Simulates | Writes to | CDC / transport |
|---|---|---|---|
| `policy-admin` | Policy administration system | PostgreSQL (`customers`, `vehicles`, `policies`, `coverages`, `endorsements`, `brokers`) | Debezium (publication `dbz_policy_admin`) |
| `claims-app` | Claims system | MongoDB `claims.claims` (nested documents, lifecycle updates) | MongoDB change streams |
| `telematics` | In-car devices on trips | Kinesis `telematics` (partition key `vehicle_id`) | — |
| `payment-gateway` | Payment provider webhooks | HTTPS POST with HMAC signature (`X-Signature: t=..,v1=..`) | API Gateway → Lambda → Kinesis |
| `bordereaux` | Broker/MGA files, 3 layouts | S3 `landing/bordereaux/broker=…/period=…/` | batch |

There are also two operational commands in the same image:

| Command | What it does |
|---|---|
| `migrate` | Creates the Postgres schema, the Debezium publication and the MongoDB collection/indexes, then exits. The run layer runs it before the generators and connectors start |
| `cdc-monitor` | Tails the Debezium topics on MSK (IAM auth) and logs, per topic, message counts, operations and **CDC lag** (read time − source commit time) as CloudWatch metrics (`Insurtech/CDC`) |

Start `policy-admin` first, because the other generators read its policies and vehicles. With no Kinesis stream or webhook URL configured, events go to stdout. With no S3 URI, files go to a local folder.

## Chaos settings

Set these with `CHAOS_JSON` or an SSM parameter (`CHAOS_SSM_PARAM`). Percentages are 0–100.

| Key | Default | Meaning |
|---|---|---|
| `out_of_order_pct` | 5 | Events held back by a random 1..`max_disorder_s` delay, so later ones overtake them |
| `max_disorder_s` | 90 | Upper bound of that delay. Keep it under the streaming watermark |
| `late_pct` | 1 | Events delivered `late_delay_s` late, after the watermark |
| `late_delay_s` | 600 | How late "late" is |
| `duplicate_pct` | 2 | Events delivered twice with the same `event_id` |
| `fraud_pct` | 4 | Claims following a fraud pattern (ground truth goes to `claims_ground_truth`) |

Every streamed event carries `event_time` (when it happened) and `sent_at` (when it was delivered). Telematics also has a per-device `seq_no`. Together these let downstream jobs measure disorder, lateness and end-to-end latency.

**Injected fraud patterns:**
- A claim within 7 days of policy start
- A claim on a cancelled or lapsed policy
- Payouts to a small ring of shared bank accounts
- An amount far above the vehicle's value
- A loss reported in a city far from the vehicle's home (telematics never goes there)

**Injected bordereaux problems:**
- Premium mismatches
- Missing policies
- Unknown policy numbers
- Late files

## Other environment variables

| Variable | Used by | Default |
|---|---|---|
| `RATE_PER_S` | all streaming generators | 5 |
| `DURATION_S` | all (0 = until stopped) | 0 |
| `SEED_CUSTOMERS` | policy-admin | 3000 |
| `PG_SECRET_ARN` or `PGHOST`/`PGUSER`/`PGPASSWORD`/`PGDATABASE` | all except telematics-only runs | — |
| `MONGO_SECRET_ARN` or `MONGO_URI` | claims-app, payment-gateway | — |
| `KINESIS_STREAM` | telematics | stdout |
| `ACTIVE_VEHICLES` | telematics | 200 |
| `WEBHOOK_URL`, `WEBHOOK_SECRET_ARN` | payment-gateway | stdout |
| `LANDING_URI` | bordereaux | `./out/landing` |
| `KAFKA_BOOTSTRAP_SERVERS`, `KAFKA_TOPIC_REGEX`, `KAFKA_IAM_AUTH` | cdc-monitor | —, `^(pas\|claims)\..*`, true |
| `BORDEREAUX_PERIOD_S` | bordereaux ("a day" compressed for a 2 h run) | 900 |

## Tests

```bash
pip install -e ".[dev]"
pytest -q                 # unit tests, no databases
pytest -q -m integration  # needs PG* and MONGO_URI (CI runs these against service containers)
```
