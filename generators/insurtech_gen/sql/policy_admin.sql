-- Policy administration system (OLTP). Captured by Debezium via logical replication.
-- Idempotent: safe to run on every generator start.

CREATE TABLE IF NOT EXISTS brokers (
    broker_id       text PRIMARY KEY,
    name            text        NOT NULL,
    commission_pct  numeric(5,2) NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS customers (
    customer_id   text PRIMARY KEY,
    full_name     text        NOT NULL,   -- PII
    date_of_birth date        NOT NULL,   -- PII
    email         text        NOT NULL,   -- PII
    phone         text        NOT NULL,   -- PII
    address_line  text        NOT NULL,   -- PII
    city          text        NOT NULL,
    postcode      text        NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS vehicles (
    vehicle_id      text PRIMARY KEY,
    customer_id     text        NOT NULL REFERENCES customers,
    registration_no text        NOT NULL,
    vin             text        NOT NULL,
    make            text        NOT NULL,
    model           text        NOT NULL,
    manufacture_year int        NOT NULL,
    value_amount    numeric(12,2) NOT NULL,  -- insured declared value, INR
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS policies (
    policy_id         text PRIMARY KEY,
    policy_number     text        NOT NULL UNIQUE,
    customer_id       text        NOT NULL REFERENCES customers,
    vehicle_id        text        NOT NULL REFERENCES vehicles,
    product           text        NOT NULL,
    channel           text        NOT NULL,
    broker_id         text        REFERENCES brokers,
    status            text        NOT NULL CHECK (status IN ('ACTIVE','CANCELLED','LAPSED','EXPIRED')),
    start_date        date        NOT NULL,
    end_date          date        NOT NULL,
    annual_premium    numeric(12,2) NOT NULL,
    sum_insured       numeric(12,2) NOT NULL,
    payment_frequency text        NOT NULL CHECK (payment_frequency IN ('ANNUAL','MONTHLY')),
    cancel_reason     text,
    version           int         NOT NULL DEFAULT 1,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS policies_status_idx ON policies (status);
CREATE INDEX IF NOT EXISTS policies_broker_idx ON policies (broker_id, updated_at);
CREATE INDEX IF NOT EXISTS policies_updated_idx ON policies (updated_at);

CREATE TABLE IF NOT EXISTS coverages (
    policy_id     text NOT NULL REFERENCES policies,
    coverage_code text NOT NULL,
    limit_amount  numeric(12,2) NOT NULL,
    deductible    numeric(12,2) NOT NULL,
    PRIMARY KEY (policy_id, coverage_code)
);

CREATE TABLE IF NOT EXISTS endorsements (
    endorsement_id  text PRIMARY KEY,
    policy_id       text        NOT NULL REFERENCES policies,
    endorsement_type text       NOT NULL,  -- ADD_COVER, CHANGE_ADDRESS, CHANGE_VEHICLE_VALUE, ...
    premium_delta   numeric(12,2) NOT NULL,
    effective_date  date        NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- Keep updated_at honest no matter who writes.
CREATE OR REPLACE FUNCTION touch_updated_at() RETURNS trigger AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END $$ LANGUAGE plpgsql;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['brokers','customers','vehicles','policies'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = t || '_touch') THEN
            EXECUTE format(
                'CREATE TRIGGER %I BEFORE UPDATE ON %I FOR EACH ROW EXECUTE FUNCTION touch_updated_at()',
                t || '_touch', t);
        END IF;
    END LOOP;
END $$;

-- CDC: full before-images on updates/deletes, so downstream sees what changed (SCD2, audit).
ALTER TABLE customers    REPLICA IDENTITY FULL;
ALTER TABLE vehicles     REPLICA IDENTITY FULL;
ALTER TABLE policies     REPLICA IDENTITY FULL;
ALTER TABLE coverages    REPLICA IDENTITY FULL;
ALTER TABLE endorsements REPLICA IDENTITY FULL;
ALTER TABLE brokers      REPLICA IDENTITY FULL;

-- Publication that the Debezium connector (pgoutput plugin) reads from.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_publication WHERE pubname = 'dbz_policy_admin') THEN
        CREATE PUBLICATION dbz_policy_admin
            FOR TABLE brokers, customers, vehicles, policies, coverages, endorsements;
    END IF;
END $$;
