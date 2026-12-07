# Source (OLTP) data model

This is what the generators in `generators/insurtech_gen/` produce on the production side, before any data platform processing.

| System | Store | Shape | Reaches the platform via |
|---|---|---|---|
| Policy admin | PostgreSQL `policyadmin` | 6 normalised tables | Debezium CDC (publication `dbz_policy_admin`) → MSK |
| Claims | MongoDB `claims` | Nested documents | Change streams CDC → MSK |
| Telematics | (device) | JSON events | Kinesis `telematics` |
| Payments | (gateway) | Signed webhook JSON | API Gateway → Lambda → Kinesis `payments` |
| Brokers | (files) | 3 CSV layouts | S3 `landing/bordereaux/` |

## 1. Policy admin: PostgreSQL

Source: [`sql/policy_admin.sql`](../generators/insurtech_gen/sql/policy_admin.sql)

```mermaid
erDiagram
    customers ||--o{ vehicles : owns
    customers ||--o{ policies : holds
    vehicles  ||--o{ policies : "insured by"
    brokers   |o--o{ policies : sells
    policies  ||--|{ coverages : includes
    policies  ||--o{ endorsements : "changed by"

    customers {
        text customer_id PK
        text full_name "PII"
        date date_of_birth "PII"
        text email "PII"
        text phone "PII"
        text address_line "PII"
        text city
        text postcode
        timestamptz created_at
        timestamptz updated_at
    }
    vehicles {
        text vehicle_id PK
        text customer_id FK
        text registration_no
        text vin
        text make
        text model
        int manufacture_year
        numeric value_amount "IDV, INR"
        timestamptz created_at
        timestamptz updated_at
    }
    brokers {
        text broker_id PK
        text name
        numeric commission_pct
        timestamptz created_at
        timestamptz updated_at
    }
    policies {
        text policy_id PK
        text policy_number UK
        text customer_id FK
        text vehicle_id FK
        text broker_id FK "null unless channel=BROKER"
        text product "COMPREHENSIVE, THIRD_PARTY, OWN_DAMAGE"
        text channel "DIRECT_WEB, DIRECT_APP, BROKER, AGENT"
        text status "ACTIVE, CANCELLED, LAPSED, EXPIRED"
        date start_date
        date end_date
        numeric annual_premium
        numeric sum_insured
        text payment_frequency "ANNUAL, MONTHLY"
        text cancel_reason
        int version "bumped on every change"
        timestamptz created_at
        timestamptz updated_at
    }
    coverages {
        text policy_id PK,FK
        text coverage_code PK "OWN_DAMAGE, THIRD_PARTY_LIABILITY, ..."
        numeric limit_amount
        numeric deductible
    }
    endorsements {
        text endorsement_id PK
        text policy_id FK
        text endorsement_type "ADD_COVER, CHANGE_VEHICLE_VALUE, ADD_DRIVER, REMOVE_COVER"
        numeric premium_delta
        date effective_date
        timestamptz created_at
    }
```

**How the generator changes it** (weighted, at `RATE_PER_S`):

| Operation | Weight | SQL effect (what CDC sees) |
|---|---|---|
| new_business | 40% | INSERT customer, vehicle, policy, 1–4 coverages |
| endorsement | 20% | INSERT endorsement, then UPDATE policies (premium, version) |
| address_change | 15% | UPDATE customers (address, city, postcode) |
| renewal | 10% | UPDATE policies (end_date +1 year, premium uplift) |
| cancellation | 8% | UPDATE policies (status CANCELLED, cancel_reason) |
| lapse | 7% | UPDATE policies (status LAPSED, NON_PAYMENT) |

**CDC-relevant details:**
- Every table has `REPLICA IDENTITY FULL`, so update and delete events carry the full before-image.
- A trigger keeps `updated_at` correct.
- `policies.version` supports optimistic concurrency and ordering.

## 2. Claims: MongoDB `claims.claims`

Source: [`claims_app.py`](../generators/insurtech_gen/claims_app.py). Each claim is one document that grows over its lifecycle.

```json
{
  "_id": "CLM-3F9A1C2B7D4E",
  "claim_number": "CLM/202612/048213",
  "policy_id": "POL-1EF4907E3CAD", "customer_id": "CUST-…", "vehicle_id": "VEH-…",
  "status": "UNDER_REVIEW",
  "channel": "MOBILE_APP",
  "loss": {
    "occurred_at": ISODate, "type": "COLLISION", "description": "…",
    "location": { "city": "Pune", "lat": 18.53, "lon": 73.86 }
  },
  "reported_at": ISODate,
  "estimated_amount": 84200, "currency": "INR",
  "reserve_amount": 80000,
  "approved_amount": 61000,
  "parties":        [ { "role": "INSURED", "name": "…", "phone": "…" }, { "role": "THIRD_PARTY", … } ],
  "adjuster":       { "id": "ADJ-…", "name": "…" },
  "documents":      [ { "doc_id": "DOC-…", "type": "PHOTO", "uploaded_at": ISODate } ],
  "notes":          [ { "at": ISODate, "text": "…" } ],
  "status_history": [ { "status": "FNOL", "at": ISODate, "by": "system" }, … ],
  "payout_account_hash": "acct_…",
  "payout": { "payout_id": "PAY-…", "amount": 61000, "bank_account_hash": "acct_…", "requested_at": ISODate },
  "created_at": ISODate, "updated_at": ISODate,
  "version": 5
}
```

**Lifecycle** (each step is a `$set` + `$push` update, guarded by `version`):

```mermaid
stateDiagram-v2
    [*] --> FNOL
    FNOL --> ASSIGNED: adjuster + photo
    ASSIGNED --> UNDER_REVIEW: reserve + note
    UNDER_REVIEW --> APPROVED: 80%
    UNDER_REVIEW --> REJECTED: 20%
    APPROVED --> PAID: payout block
    PAID --> CLOSED
    REJECTED --> CLOSED
    CLOSED --> [*]
```

**Other collections and settings:**
- `claims_ground_truth` (`_id`, `fraud_type`, `at`) records which claims are fraudulent. It's used only to score detection.
- Indexes: `policy_id`, `(status, updated_at)` and `payout.bank_account_hash`.
- A JSON-schema validator is set, and pre/post images are on for CDC.

## 3. Telematics events: Kinesis `telematics`

Source: [`telematics.py`](../generators/insurtech_gen/telematics.py). The partition key is `vehicle_id`.

```json
{
  "event_id": "uuid", "event_type": "ping | trip_start | trip_end | harsh_brake | harsh_accel | speeding",
  "device_id": "DEV-…", "vehicle_id": "VEH-…", "policy_id": "POL-…", "trip_id": "TRIP-…",
  "seq_no": 1842,
  "event_time": "2026-12-07T08:21:52.623Z",
  "sent_at":    "2026-12-07T08:21:52.623Z",
  "lat": 28.581567, "lon": 77.181516, "speed_kmh": 62.4, "heading_deg": 153.4, "accel_g": -0.41,
  "schema_version": 1
}
```

## 4. Payment webhooks: Kinesis `payments`

Source: [`payment_gateway.py`](../generators/insurtech_gen/payment_gateway.py). The `X-Signature: t=…,v1=<HMAC-SHA256>` header is verified at the edge.

```json
{
  "event_id": "evt_…", "event_type": "payment.authorized | payment.captured | payment.failed | refund.processed | payout.processed | chargeback.created",
  "payment_id": "pay_…", "status": "AUTHORIZED | CAPTURED | FAILED | REFUNDED | PAID | DISPUTED",
  "policy_id": "POL-…", "customer_id": "CUST-…", "claim_id": "CLM-… (payouts only)",
  "amount": 3099.64, "currency": "INR",
  "method": "UPI | CARD | NETBANKING | NACH_MANDATE | IMPS",
  "purpose": "PREMIUM | PREMIUM_REFUND | CLAIM_PAYOUT",
  "payer_account_hash": "acct_… (premiums)", "payee_account_hash": "acct_… (payouts)",
  "failure_reason": "INSUFFICIENT_FUNDS | MANDATE_REVOKED | … (failed only)",
  "event_time": "…", "sent_at": "…", "gateway": "simpay", "schema_version": 1
}
```

## 5. Broker bordereaux: S3 files

Source: [`bordereaux.py`](../generators/insurtech_gen/bordereaux.py). Files land at `landing/bordereaux/broker=<id>/period=<yyyy-mm-ddTHHMM>/…`

| Broker | Format | Columns |
|---|---|---|
| BRK001 Shield | CSV, `dd/mm/yyyy`, `₹1,23,456.00` | Policy Ref, Insured Name, Inception Date, Expiry Date, Gross Premium, Commission %, Commission Amount, Status |
| BRK002 CoverWise | Pipe-delimited, ISO dates | policy_number, insured_name, start_date, end_date, gross_premium, commission_amount, txn_type (NEW/MTA/CAN), reported_at |
| BRK003 Apex MGA | Title line, then semicolons, `yyyymmdd`, paise, padded, TOTAL row | COMMISSION_PAISE, POLICY_NO, CLIENT, EFF_DATE, EXP_DATE, PREMIUM_PAISE, STAT |

## How the sources join

| Key | Links |
|---|---|
| `policy_id` | policies ↔ claims ↔ telematics ↔ payments |
| `vehicle_id` | vehicles ↔ telematics ↔ claims (the home city is derived from it, so loss location vs GPS is checkable) |
| `customer_id` | customers ↔ claims ↔ payments |
| `policy_number` | policies ↔ bordereaux (brokers don't know internal ids) |
| `bank_account_hash` | claims payout ↔ payout webhooks (fraud-ring detection) |
