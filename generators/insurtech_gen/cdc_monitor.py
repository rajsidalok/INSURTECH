"""CDC monitor: tails the Debezium topics on MSK and reports what is flowing.

Every LOG_EVERY_S seconds it logs, per topic: message count, operations (c/u/d/r),
and **CDC lag** = time the message was read - time the change was committed in the
source database (Debezium `source.ts_ms`). Metrics are written in CloudWatch Embedded
Metric Format, so they appear as CloudWatch metrics (namespace Insurtech/CDC) with no
extra API calls.

Authenticates to MSK Serverless with IAM (SASL/OAUTHBEARER token from the task role).
"""

from __future__ import annotations

import json
import logging
import os
import signal
import statistics
import sys
import time
from collections import Counter, defaultdict

from .config import Settings

log = logging.getLogger(__name__)


def parse_debezium(value: bytes | None) -> tuple[str | None, int | None]:
    """Return (op, source commit ts in ms) from a Debezium JSON envelope (schemas disabled)."""
    if not value:
        return "tombstone", None
    try:
        msg = json.loads(value)
    except ValueError:
        return None, None
    if "payload" in msg and isinstance(msg["payload"], dict):  # schemas.enable=true envelope
        msg = msg["payload"]
    if not isinstance(msg, dict):
        return None, None
    source = msg.get("source") or {}
    ts = source.get("ts_ms") or msg.get("ts_ms")
    return msg.get("op"), int(ts) if ts is not None else None


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100, method="inclusive")[int(pct) - 1]


class TopicStats:
    def __init__(self) -> None:
        self.count: Counter[str] = Counter()
        self.ops: dict[str, Counter[str]] = defaultdict(Counter)
        self.lags: dict[str, list[float]] = defaultdict(list)

    def record(self, topic: str, value: bytes | None, now_ms: int) -> None:
        op, ts = parse_debezium(value)
        self.count[topic] += 1
        self.ops[topic][op or "unknown"] += 1
        # Snapshot reads ("r") replay old rows; their lag isn't meaningful.
        if ts is not None and op in ("c", "u", "d"):
            self.lags[topic].append(max(0, now_ms - ts))

    def flush(self, out=sys.stdout) -> dict:
        report = {}
        for topic, n in sorted(self.count.items()):
            lags = self.lags.get(topic, [])
            report[topic] = {
                "messages": n,
                "ops": dict(self.ops[topic]),
                "lag_p50_ms": round(percentile(lags, 50)),
                "lag_p95_ms": round(percentile(lags, 95)),
                "lag_max_ms": round(max(lags)) if lags else 0,
            }
            # CloudWatch Embedded Metric Format: one log line -> metrics, no PutMetricData calls.
            out.write(
                json.dumps(
                    {
                        "_aws": {
                            "Timestamp": int(time.time() * 1000),
                            "CloudWatchMetrics": [
                                {
                                    "Namespace": "Insurtech/CDC",
                                    "Dimensions": [["Topic"]],
                                    "Metrics": [
                                        {"Name": "Messages", "Unit": "Count"},
                                        {"Name": "CdcLagP50", "Unit": "Milliseconds"},
                                        {"Name": "CdcLagP95", "Unit": "Milliseconds"},
                                    ],
                                }
                            ],
                        },
                        "Topic": topic,
                        "Messages": n,
                        "CdcLagP50": report[topic]["lag_p50_ms"],
                        "CdcLagP95": report[topic]["lag_p95_ms"],
                    }
                )
                + "\n"
            )
        out.flush()
        self.__init__()
        return report


def consumer_config(settings: Settings) -> dict:
    cfg = {
        "bootstrap.servers": settings.kafka_bootstrap,
        "group.id": "insurtech-cdc-monitor",
        "auto.offset.reset": "earliest",
        "enable.auto.commit": True,
        "client.id": "cdc-monitor",
    }
    if settings.kafka_iam:
        from aws_msk_iam_sasl_signer import MSKAuthTokenProvider

        region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION", "ap-southeast-2")

        def oauth_cb(_config: str) -> tuple[str, float]:
            token, expiry_ms = MSKAuthTokenProvider.generate_auth_token(region)
            return token, expiry_ms / 1000

        cfg.update({"security.protocol": "SASL_SSL", "sasl.mechanisms": "OAUTHBEARER", "oauth_cb": oauth_cb})
    return cfg


def main(settings: Settings) -> None:
    from confluent_kafka import Consumer, KafkaException

    if not settings.kafka_bootstrap:
        sys.exit("KAFKA_BOOTSTRAP_SERVERS is required")
    consumer = Consumer(consumer_config(settings))
    consumer.subscribe([settings.kafka_topic_regex])  # a leading ^ makes it a regex subscription
    stats, stopping = TopicStats(), False

    def stop(*_: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    last = time.monotonic()
    log.info("tailing %s on %s", settings.kafka_topic_regex, settings.kafka_bootstrap)
    try:
        while not stopping:
            msg = consumer.poll(1.0)
            if msg is not None:
                if msg.error():
                    log.warning("kafka error: %s", msg.error())
                else:
                    stats.record(msg.topic(), msg.value(), int(time.time() * 1000))
            if time.monotonic() - last >= settings.log_every_s:
                log.info(json.dumps({"cdc": stats.flush()}))
                last = time.monotonic()
    except KafkaException:
        log.exception("consumer failed")
        raise
    finally:
        consumer.close()
