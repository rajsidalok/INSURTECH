"""Runtime configuration, from environment variables (set by the ECS task definition).

Chaos settings can also come from an SSM parameter (JSON), so they can be changed
for a run without rebuilding images: set CHAOS_SSM_PARAM=/insurtech/chaos.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def _env_float(name: str, default: float) -> float:
    return float(_env(name, str(default)))


def _env_int(name: str, default: int) -> int:
    return int(_env(name, str(default)))


@dataclass
class ChaosSettings:
    """How badly delivery should misbehave. Percentages are 0-100."""

    out_of_order_pct: float = 5.0  # events held back by a random delay, so later events overtake them
    max_disorder_s: float = 90.0  # upper bound of that delay (keep under the streaming watermark)
    late_pct: float = 1.0  # events delivered after the watermark has passed
    late_delay_s: float = 600.0  # how late those are
    duplicate_pct: float = 2.0  # events delivered twice (same event_id), like producer/webhook retries
    fraud_pct: float = 4.0  # share of claims/payments that follow a fraud pattern

    @classmethod
    def from_mapping(cls, data: dict) -> ChaosSettings:
        known = {f.name for f in fields(cls)}
        return cls(**{k: float(v) for k, v in data.items() if k in known})


def load_chaos() -> ChaosSettings:
    raw = _env("CHAOS_JSON")
    param = _env("CHAOS_SSM_PARAM")
    if raw is None and param:
        import boto3

        raw = boto3.client("ssm").get_parameter(Name=param)["Parameter"]["Value"]
    return ChaosSettings.from_mapping(json.loads(raw)) if raw else ChaosSettings()


def load_secret_json(secret_arn: str) -> dict:
    import boto3

    value = boto3.client("secretsmanager").get_secret_value(SecretId=secret_arn)["SecretString"]
    return json.loads(value)


@dataclass
class Settings:
    generator: str = field(default_factory=lambda: _env("GENERATOR", "") or "")
    rate_per_s: float = field(default_factory=lambda: _env_float("RATE_PER_S", 5.0))
    duration_s: float = field(default_factory=lambda: _env_float("DURATION_S", 0.0))  # 0 = until stopped
    seed: int = field(default_factory=lambda: _env_int("SEED", 42))
    log_every_s: float = field(default_factory=lambda: _env_float("LOG_EVERY_S", 30.0))

    # policy admin
    seed_customers: int = field(default_factory=lambda: _env_int("SEED_CUSTOMERS", 3000))

    # telematics
    kinesis_stream: str | None = field(default_factory=lambda: _env("KINESIS_STREAM"))
    active_vehicles: int = field(default_factory=lambda: _env_int("ACTIVE_VEHICLES", 200))

    # payment gateway
    webhook_url: str | None = field(default_factory=lambda: _env("WEBHOOK_URL"))
    webhook_secret: str | None = field(default_factory=lambda: _env("WEBHOOK_SECRET"))
    webhook_secret_arn: str | None = field(default_factory=lambda: _env("WEBHOOK_SECRET_ARN"))

    # bordereaux
    landing_uri: str = field(default_factory=lambda: _env("LANDING_URI", "./out/landing") or "")
    bordereaux_period_s: float = field(default_factory=lambda: _env_float("BORDEREAUX_PERIOD_S", 900.0))

    # databases
    pg_secret_arn: str | None = field(default_factory=lambda: _env("PG_SECRET_ARN"))
    mongo_uri: str | None = field(default_factory=lambda: _env("MONGO_URI"))
    mongo_secret_arn: str | None = field(default_factory=lambda: _env("MONGO_SECRET_ARN"))
    mongo_db: str = field(default_factory=lambda: _env("MONGO_DB", "claims") or "claims")

    # cdc-monitor
    kafka_bootstrap: str | None = field(default_factory=lambda: _env("KAFKA_BOOTSTRAP_SERVERS"))
    kafka_topic_regex: str = field(default_factory=lambda: _env("KAFKA_TOPIC_REGEX", r"^(pas|claims)\..*") or "")
    kafka_iam: bool = field(default_factory=lambda: (_env("KAFKA_IAM_AUTH", "true") or "true").lower() == "true")

    chaos: ChaosSettings = field(default_factory=load_chaos)

    def resolved_webhook_secret(self) -> str:
        if self.webhook_secret:
            return self.webhook_secret
        if self.webhook_secret_arn:
            return load_secret_json(self.webhook_secret_arn)["secret"]
        return "local-dev-secret"
