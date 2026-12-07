"""Where generated events go. Each streaming generator writes to one sink.

Real targets (Kinesis, HTTPS webhook, S3) are used when configured; otherwise events go
to stdout / a local folder so every generator can be run and tested without AWS.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import sys
import time
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)


class EventSink(Protocol):
    def send(self, events: list[dict]) -> None: ...


class StdoutSink:
    def __init__(self, stream=sys.stdout) -> None:
        self.stream = stream

    def send(self, events: list[dict]) -> None:
        for e in events:
            self.stream.write(json.dumps(e, separators=(",", ":")) + "\n")
        self.stream.flush()


class KinesisSink:
    """PutRecords in batches of up to 500, retrying only the records Kinesis rejected."""

    MAX_BATCH = 500

    def __init__(self, stream_name: str, partition_key: str, client=None) -> None:
        import boto3

        self.stream_name = stream_name
        self.partition_key = partition_key
        self.client = client or boto3.client("kinesis")

    def send(self, events: list[dict]) -> None:
        for i in range(0, len(events), self.MAX_BATCH):
            self._put(events[i : i + self.MAX_BATCH])

    def _put(self, batch: list[dict], attempt: int = 0) -> None:
        records = [
            {"Data": json.dumps(e, separators=(",", ":")).encode(), "PartitionKey": str(e[self.partition_key])}
            for e in batch
        ]
        resp = self.client.put_records(StreamName=self.stream_name, Records=records)
        if resp.get("FailedRecordCount", 0) == 0:
            return
        failed = [e for e, r in zip(batch, resp["Records"], strict=True) if "ErrorCode" in r]
        if attempt >= 5:
            log.error("dropping %d records after retries (throttled?)", len(failed))
            return
        time.sleep(min(2**attempt * 0.1, 2.0))  # backoff: ProvisionedThroughputExceeded
        self._put(failed, attempt + 1)


def sign_webhook(secret: str, body: bytes, timestamp: int) -> str:
    """Stripe-style signature: HMAC-SHA256 over "<timestamp>.<body>"."""
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={mac}"


def verify_webhook(secret: str, body: bytes, header: str, tolerance_s: int = 300, now: int | None = None) -> bool:
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    try:
        ts = int(parts["t"])
    except (KeyError, ValueError):
        return False
    if abs((now or int(time.time())) - ts) > tolerance_s:
        return False
    expected = sign_webhook(secret, body, ts).split("v1=", 1)[1]
    return hmac.compare_digest(expected, parts.get("v1", ""))


class WebhookSink:
    """POSTs each event as a signed webhook, retrying 5xx/timeouts like a real gateway."""

    def __init__(self, url: str, secret: str, session=None) -> None:
        import requests

        self.url = url
        self.secret = secret
        self.session = session or requests.Session()

    def send(self, events: list[dict]) -> None:
        for e in events:
            body = json.dumps(e, separators=(",", ":")).encode()
            for attempt in range(4):
                headers = {
                    "Content-Type": "application/json",
                    "X-Signature": sign_webhook(self.secret, body, int(time.time())),
                    "X-Event-Id": e["event_id"],
                }
                try:
                    r = self.session.post(self.url, data=body, headers=headers, timeout=5)
                    if r.status_code < 500:
                        if r.status_code >= 400:
                            log.warning("webhook rejected %s: %s", r.status_code, r.text[:200])
                        break
                except Exception as exc:  # network error: retry, which may create a real duplicate
                    log.warning("webhook attempt %d failed: %s", attempt + 1, exc)
                time.sleep(0.5 * 2**attempt)


class FileStore:
    """Writes files to s3://bucket/prefix or a local directory."""

    def __init__(self, uri: str, client=None) -> None:
        self.uri = uri.rstrip("/")
        self.is_s3 = self.uri.startswith("s3://")
        if self.is_s3:
            import boto3

            self.bucket, _, self.prefix = self.uri[5:].partition("/")
            self.client = client or boto3.client("s3")

    def put(self, key: str, data: bytes) -> str:
        if self.is_s3:
            full_key = f"{self.prefix}/{key}" if self.prefix else key
            self.client.put_object(Bucket=self.bucket, Key=full_key, Body=data)
            return f"s3://{self.bucket}/{full_key}"
        path = Path(self.uri) / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)
