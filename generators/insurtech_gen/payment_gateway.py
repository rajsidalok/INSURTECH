"""Payment gateway simulator: sends signed webhooks, like Razorpay/Stripe would.

Event types (one payment moves through several):
  payment.authorized -> payment.captured | payment.failed      premium collections
  refund.processed                                             cancellations
  payout.processed                                             claim payouts (from PAID claims)
  chargeback.created                                           disputes on recent captures

Webhooks are notorious for arriving out of order (captured before authorized) and more
than once (retries share the same event_id); the ChaosBuffer makes both happen.
"""

from __future__ import annotations

import logging
import random
import uuid
from collections import Counter, deque
from datetime import timedelta

from .chaos import ChaosBuffer
from .config import Settings
from .db import active_policies, mongo_db, pg_connect
from .model import bank_account_hash, iso, utcnow
from .runner import Runner
from .sinks import EventSink, StdoutSink, WebhookSink

log = logging.getLogger(__name__)

METHODS = ("UPI", "CARD", "NETBANKING", "NACH_MANDATE")
FAILURE_REASONS = ("INSUFFICIENT_FUNDS", "MANDATE_REVOKED", "CARD_EXPIRED", "BANK_DECLINED", "TIMEOUT")


class PaymentGateway:
    def __init__(self, settings: Settings, policies: list[dict], sink: EventSink, claims_db=None, rng=None) -> None:
        self.settings = settings
        self.rng = rng or random.Random(settings.seed + 4)
        self.policies = [p for p in policies if p["status"] == "ACTIVE"]
        self.sink = sink
        self.claims_db = claims_db
        self.buffer = ChaosBuffer(settings.chaos, random.Random(settings.seed + 5))
        self.stats: Counter[str] = Counter()
        self.recent_captures: deque[dict] = deque(maxlen=500)
        self.paid_claims_seen: set[str] = set()
        if not self.policies:
            raise RuntimeError("no active policies found: run policy-admin first")

    def _event(self, event_type: str, payment_id: str, **fields) -> dict:
        return {
            "event_id": "evt_" + uuid.uuid4().hex[:24],
            "event_type": event_type,
            "payment_id": payment_id,
            "event_time": iso(utcnow() + timedelta(milliseconds=fields.pop("offset_ms", 0))),
            "currency": "INR",
            "gateway": "simpay",
            "schema_version": 1,
            **fields,
        }

    def _emit(self, event: dict) -> None:
        self.buffer.submit(event)
        self.stats[event["event_type"]] += 1

    def step(self) -> None:
        roll = self.rng.random()
        if roll < 0.80:
            self.premium_collection()
        elif roll < 0.88:
            self.refund()
        elif roll < 0.92:
            self.chargeback()
        else:
            self.claim_payouts()

    def premium_collection(self) -> None:
        rng = self.rng
        p = rng.choice(self.policies)
        amount = float(p["annual_premium"])
        if p["payment_frequency"] == "MONTHLY":
            amount = round(amount / 12, 2)
        payment_id = "pay_" + uuid.uuid4().hex[:20]
        common = {
            "policy_id": p["policy_id"],
            "customer_id": p["customer_id"],
            "amount": amount,
            "method": rng.choices(METHODS, weights=(45, 25, 10, 20))[0],
            "payer_account_hash": bank_account_hash(f"{p['customer_id']}-primary"),
            "purpose": "PREMIUM",
        }
        # The capture/failure happens a few seconds after authorization.
        lag_ms = rng.randint(200, 4000)
        self._emit(self._event("payment.authorized", payment_id, status="AUTHORIZED", offset_ms=-lag_ms, **common))
        # Higher failure share on mandates: that's where lapse risk comes from.
        fail_p = 0.15 if common["method"] == "NACH_MANDATE" else 0.06
        if rng.random() < fail_p:
            self._emit(
                self._event(
                    "payment.failed",
                    payment_id,
                    status="FAILED",
                    failure_reason=rng.choice(FAILURE_REASONS),
                    **common,
                )
            )
        else:
            captured = self._event("payment.captured", payment_id, status="CAPTURED", **common)
            self._emit(captured)
            self.recent_captures.append(captured)

    def refund(self) -> None:
        if not self.recent_captures:
            return
        c = self.rng.choice(self.recent_captures)
        self._emit(
            self._event(
                "refund.processed",
                c["payment_id"],
                status="REFUNDED",
                policy_id=c["policy_id"],
                customer_id=c["customer_id"],
                amount=round(c["amount"] * self.rng.choice((1.0, 0.5, 0.25)), 2),
                purpose="PREMIUM_REFUND",
            )
        )

    def chargeback(self) -> None:
        if not self.recent_captures:
            return
        c = self.rng.choice(self.recent_captures)
        self._emit(
            self._event(
                "chargeback.created",
                c["payment_id"],
                status="DISPUTED",
                policy_id=c["policy_id"],
                customer_id=c["customer_id"],
                amount=c["amount"],
                reason=self.rng.choice(("FRAUDULENT", "NOT_RECOGNISED", "DUPLICATE")),
                purpose="PREMIUM",
            )
        )

    def claim_payouts(self) -> None:
        """Pay out claims the claims system has marked PAID (the payout instruction)."""
        if self.claims_db is None:
            return
        since = utcnow() - timedelta(minutes=30)
        cursor = self.claims_db.claims.find(
            {"status": {"$in": ["PAID", "CLOSED"]}, "payout": {"$exists": True}, "updated_at": {"$gte": since}},
            {"policy_id": 1, "customer_id": 1, "payout": 1},
        ).limit(50)
        for claim in cursor:
            if claim["_id"] in self.paid_claims_seen:
                continue
            self.paid_claims_seen.add(claim["_id"])
            payout = claim["payout"]
            self._emit(
                self._event(
                    "payout.processed",
                    payout["payout_id"],
                    status="PAID",
                    claim_id=claim["_id"],
                    policy_id=claim["policy_id"],
                    customer_id=claim.get("customer_id"),
                    amount=float(payout["amount"]),
                    payee_account_hash=payout["bank_account_hash"],
                    method="IMPS",
                    purpose="CLAIM_PAYOUT",
                )
            )

    def flush(self) -> None:
        due = self.buffer.due()
        if due:
            self.sink.send(due)
            self.stats["delivered"] += len(due)

    def drain(self) -> None:
        self.sink.send(self.buffer.drain())

    def report(self) -> dict:
        return {**self.stats, "chaos": dict(self.buffer.stats), "buffered": len(self.buffer)}


def main(settings: Settings) -> None:
    conn = pg_connect(settings)
    policies = active_policies(conn)
    conn.close()
    sink: EventSink = (
        WebhookSink(settings.webhook_url, settings.resolved_webhook_secret()) if settings.webhook_url else StdoutSink()
    )
    claims_db = mongo_db(settings) if (settings.mongo_uri or settings.mongo_secret_arn) else None
    gw = PaymentGateway(settings, policies, sink, claims_db=claims_db)
    Runner(settings.rate_per_s, settings.duration_s, settings.log_every_s).run(
        step=gw.step, tick=gw.flush, stats=gw.report, on_stop=gw.drain
    )
