"""Broker bordereaux simulator: periodic files from brokers/MGAs into the S3 landing zone.

Each broker reports the policies it sold in its own format, which is the realistic
pain of bordereaux ingestion:

  BRK001 shield_csv      comma CSV, Title Case headers, dd/mm/yyyy dates, "₹1,23,456.00" amounts
  BRK002 coverwise_pipe  pipe-delimited, snake_case, ISO dates, plain decimals, txn_type codes
  BRK003 apex_semicolon  title line before the header, semicolons, yyyymmdd dates,
                         amounts in paise, padded fields, a TOTAL row at the end

Data problems are injected for the reconciliation job to find: premiums that differ
from the policy system, policies the insurer doesn't know, missing policies, and files
that arrive late (stamped with an earlier period).
"""

from __future__ import annotations

import csv
import io
import json
import logging
import random
import time
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal

from .config import Settings
from .db import pg_connect
from .model import BROKERS, Broker, utcnow
from .sinks import FileStore

log = logging.getLogger(__name__)


def inr(amount: Decimal) -> str:
    """Indian digit grouping: 1,23,45,678.90"""
    whole, frac = f"{amount:.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return "₹" + ",".join([*groups, tail]) + "." + frac


def txn_type(row: dict) -> str:
    if row["status"] in ("CANCELLED", "LAPSED"):
        return "CAN"
    return "NEW" if row["version"] == 1 else "MTA"  # mid-term adjustment


def render(broker: Broker, rows: list[dict], period_start: datetime) -> bytes:
    buf = io.StringIO()
    if broker.layout == "shield_csv":
        w = csv.writer(buf)
        w.writerow(
            [
                "Policy Ref",
                "Insured Name",
                "Inception Date",
                "Expiry Date",
                "Gross Premium",
                "Commission %",
                "Commission Amount",
                "Status",
            ]
        )
        for r in rows:
            w.writerow(
                [
                    r["policy_number"],
                    r["full_name"],
                    f"{r['start_date']:%d/%m/%Y}",
                    f"{r['end_date']:%d/%m/%Y}",
                    inr(r["premium"]),
                    f"{broker.commission_pct}",
                    inr(r["commission"]),
                    r["status"].title(),
                ]
            )
    elif broker.layout == "coverwise_pipe":
        w = csv.writer(buf, delimiter="|")
        w.writerow(
            [
                "policy_number",
                "insured_name",
                "start_date",
                "end_date",
                "gross_premium",
                "commission_amount",
                "txn_type",
                "reported_at",
            ]
        )
        for r in rows:
            w.writerow(
                [
                    r["policy_number"],
                    r["full_name"],
                    r["start_date"].isoformat(),
                    r["end_date"].isoformat(),
                    f"{r['premium']:.2f}",
                    f"{r['commission']:.2f}",
                    txn_type(r),
                    utcnow().isoformat(),
                ]
            )
    elif broker.layout == "apex_semicolon":
        buf.write(f"Apex Underwriting MGA - Bordereau for period starting {period_start:%Y-%m-%d %H:%M} UTC\n")
        w = csv.writer(buf, delimiter=";")
        w.writerow(["COMMISSION_PAISE", "POLICY_NO", "CLIENT", "EFF_DATE", "EXP_DATE", "PREMIUM_PAISE", "STAT"])
        total = 0
        for r in rows:
            paise = int(r["premium"] * 100)
            total += paise
            w.writerow(
                [
                    int(r["commission"] * 100),
                    f" {r['policy_number']} ",
                    f"{r['full_name']:<30}",
                    f"{r['start_date']:%Y%m%d}",
                    f"{r['end_date']:%Y%m%d}",
                    paise,
                    r["status"][:3],
                ]
            )
        w.writerow(["", "TOTAL", "", "", "", total, ""])
    else:
        raise ValueError(f"unknown layout {broker.layout}")
    return buf.getvalue().encode("utf-8")


class BordereauxProducer:
    def __init__(self, settings: Settings, store: FileStore, conn=None, rng=None) -> None:
        self.settings = settings
        self.store = store
        self.conn = conn
        self.rng = rng or random.Random(settings.seed + 6)
        self.stats: Counter[str] = Counter()

    def fetch(self, broker_id: str, since: datetime, until: datetime) -> list[dict]:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT p.policy_number, c.full_name, p.start_date, p.end_date, p.annual_premium AS premium,
                       p.status, p.version
                FROM policies p JOIN customers c USING (customer_id)
                WHERE p.broker_id = %s AND p.updated_at >= %s AND p.updated_at < %s
                ORDER BY p.updated_at
                """,
                (broker_id, since, until),
            )
            cols = [c.name for c in cur.description]
            rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
        self.conn.commit()
        return rows

    def corrupt(self, broker: Broker, rows: list[dict]) -> tuple[list[dict], Counter]:
        """Inject the discrepancies a reconciliation job must catch."""
        rng, issues = self.rng, Counter()
        out = []
        for r in rows:
            r = dict(r)
            roll = rng.random()
            if roll < 0.03:
                issues["dropped_policy"] += 1
                continue
            if roll < 0.10:
                r["premium"] = (r["premium"] * Decimal(str(rng.uniform(0.95, 1.05)))).quantize(Decimal("0.01"))
                issues["premium_mismatch"] += 1
            out.append(r)
        if out and rng.random() < 0.3:
            ghost = dict(rng.choice(out))
            ghost["policy_number"] = f"MTR/{ghost['start_date']:%Y}/{rng.randint(0, 9_999_999):07d}"
            out.append(ghost)
            issues["unknown_policy"] += 1
        for r in out:
            r["commission"] = (r["premium"] * Decimal(str(broker.commission_pct)) / 100).quantize(Decimal("0.01"))
        return out, issues

    def produce(self, period_start: datetime, period_end: datetime) -> list[str]:
        written = []
        for broker in BROKERS:
            rows, issues = self.corrupt(broker, self.fetch(broker.broker_id, period_start, period_end))
            stamp = period_start
            late = self.rng.random() < self.settings.chaos.late_pct * 5 / 100
            if late:
                # Late file: a previous period's file shows up now.
                stamp = period_start - timedelta(seconds=self.settings.bordereaux_period_s)
                issues["late_file"] += 1
            ext = {"shield_csv": "csv", "coverwise_pipe": "txt", "apex_semicolon": "csv"}[broker.layout]
            key = (
                f"bordereaux/broker={broker.broker_id}/period={stamp:%Y-%m-%dT%H%M}/"
                f"{broker.broker_id}_{stamp:%Y%m%d_%H%M}_{int(time.time())}.{ext}"
            )
            written.append(self.store.put(key, render(broker, rows, stamp)))
            self.stats["files"] += 1
            self.stats["rows"] += len(rows)
            self.stats.update(issues)
            log.info(json.dumps({"file": key, "rows": len(rows), "issues": dict(issues)}))
        return written


def main(settings: Settings) -> None:
    producer = BordereauxProducer(settings, FileStore(settings.landing_uri), conn=pg_connect(settings))
    period = timedelta(seconds=settings.bordereaux_period_s)
    period_start = utcnow() - period
    started = time.monotonic()
    while not settings.duration_s or time.monotonic() - started < settings.duration_s:
        period_end = period_start + period
        wait = (period_end - utcnow()).total_seconds()
        if wait > 0:
            time.sleep(min(wait, 30))
            continue
        producer.produce(period_start, period_end)
        period_start = period_end
    log.info(json.dumps({"final_stats": dict(producer.stats)}))
