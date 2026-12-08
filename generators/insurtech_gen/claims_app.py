"""Claims system simulator (MongoDB).

Claims are long-lived nested documents, which is why insurers often keep them in a
document store. The simulator files FNOLs against real policies (read from the policy
admin database) and moves open claims through their lifecycle with $set/$push updates,
so MongoDB change streams emit inserts *and* partial updates for CDC.

Fraud patterns are injected at `chaos.fraud_pct`. Ground truth goes to a separate
`claims_ground_truth` collection used only to score detection, never by detection itself.
"""

from __future__ import annotations

import logging
import random
from collections import Counter
from datetime import timedelta

from faker import Faker
from pymongo import ASCENDING, ReturnDocument
from pymongo.errors import OperationFailure

from .config import Settings
from .db import active_policies, mongo_db, pg_connect
from .model import bank_account_hash, home_city, new_id, other_city, utcnow
from .runner import Runner

log = logging.getLogger(__name__)

LOSS_TYPES = ("COLLISION", "THEFT", "FLOOD", "FIRE", "VANDALISM", "WINDSCREEN", "THIRD_PARTY_INJURY")
FRAUD_TYPES = ("early_claim", "lapsed_or_cancelled_policy", "payout_ring", "inflated_amount", "location_mismatch")

# status -> possible next statuses (weights)
LIFECYCLE = {
    "FNOL": {"ASSIGNED": 1},
    "ASSIGNED": {"UNDER_REVIEW": 1},
    "UNDER_REVIEW": {"APPROVED": 8, "REJECTED": 2},
    "APPROVED": {"PAID": 1},
    "PAID": {"CLOSED": 1},
    "REJECTED": {"CLOSED": 1},
}

CLAIM_VALIDATOR = {
    "$jsonSchema": {
        "bsonType": "object",
        "required": ["_id", "claim_number", "policy_id", "status", "loss", "reported_at", "created_at"],
        "properties": {
            "status": {"enum": [*LIFECYCLE, "CLOSED"]},
            "estimated_amount": {"bsonType": ["double", "int", "long", "decimal"]},
        },
    }
}


def ensure_claims_collection(db) -> None:
    """Create the claims collection, validator and indexes (idempotent). Also run by `migrate`."""
    if "claims" not in db.list_collection_names():
        try:
            # Pre/post images let CDC emit full documents for updates (MongoDB 6+, replica sets like Atlas).
            db.create_collection("claims", validator=CLAIM_VALIDATOR, changeStreamPreAndPostImages={"enabled": True})
        except OperationFailure as exc:  # e.g. a standalone test server or a restricted tier
            log.warning("pre/post images unavailable (%s); creating without", exc)
            db.create_collection("claims", validator=CLAIM_VALIDATOR)
    db.claims.create_index([("policy_id", ASCENDING)])
    db.claims.create_index([("status", ASCENDING), ("updated_at", ASCENDING)])
    db.claims.create_index([("payout.bank_account_hash", ASCENDING)])


class ClaimsApp:
    def __init__(self, settings: Settings, db=None, pg_conn=None) -> None:
        self.settings = settings
        self.rng = random.Random(settings.seed + 1)
        self.fake = Faker("en_IN")
        self.fake.seed_instance(settings.seed + 1)
        self.db = db if db is not None else mongo_db(settings)
        self.pg = pg_conn or pg_connect(settings)
        self.policies: list[dict] = []
        self.stats: Counter[str] = Counter()
        # A small pool of mule accounts shared by a fraud ring.
        self.ring_accounts = [bank_account_hash(f"ring-{i}") for i in range(3)]

    def setup(self) -> None:
        ensure_claims_collection(self.db)
        self.refresh_policies()

    def refresh_policies(self) -> None:
        self.policies = active_policies(self.pg)
        self.pg.commit()  # end the read transaction so we see new policies next time

    # ---------- operations ----------
    def step(self) -> None:
        if self.stats["steps"] % 200 == 0:
            self.refresh_policies()
        self.stats["steps"] += 1
        # Keep a balance between filing new claims and progressing existing ones.
        if self.stats["fnol"] < 20 or self.rng.random() < 0.35:
            self.file_fnol()
        else:
            self.progress_claim()

    def _pick_policy(self, fraud_type: str | None) -> dict | None:
        if not self.policies:
            return None
        today = utcnow().date()
        if fraud_type == "early_claim":
            pool = [p for p in self.policies if p["status"] == "ACTIVE" and (today - p["start_date"]).days <= 7]
        elif fraud_type == "lapsed_or_cancelled_policy":
            pool = [p for p in self.policies if p["status"] in ("CANCELLED", "LAPSED")]
        else:
            pool = [p for p in self.policies if p["status"] == "ACTIVE" and (today - p["start_date"]).days > 7]
        return self.rng.choice(pool) if pool else None

    def file_fnol(self) -> str | None:
        rng, now = self.rng, utcnow()
        fraud_type = rng.choice(FRAUD_TYPES) if rng.uniform(0, 100) < self.settings.chaos.fraud_pct else None
        policy = self._pick_policy(fraud_type)
        if policy is None:
            policy, fraud_type = self._pick_policy(None), None
        if policy is None:
            return None

        vehicle_value = float(policy["value_amount"])
        est = round(vehicle_value * rng.uniform(0.02, 0.25), -2)
        if fraud_type == "inflated_amount":
            est = round(vehicle_value * rng.uniform(1.2, 1.8), -2)
        city = (
            other_city(policy["vehicle_id"]) if fraud_type == "location_mismatch" else home_city(policy["vehicle_id"])
        )
        # Business-late data: most losses are reported the same day, some days later.
        loss_at = now - timedelta(hours=rng.choice((1, 2, 5, 12, 24, 48, 96, 240)) * rng.random())

        claim_id = new_id("CLM")
        doc = {
            "_id": claim_id,
            "claim_number": f"CLM/{now:%Y%m}/{claim_id[4:]}",
            "policy_id": policy["policy_id"],
            "customer_id": policy["customer_id"],
            "vehicle_id": policy["vehicle_id"],
            "status": "FNOL",
            "channel": rng.choice(("MOBILE_APP", "CALL_CENTRE", "BROKER", "WEB")),
            "loss": {
                "occurred_at": loss_at,
                "type": rng.choice(LOSS_TYPES),
                "description": self.fake.sentence(nb_words=12),
                "location": {
                    "city": city.name,
                    "lat": round(city.lat + rng.uniform(-0.08, 0.08), 6),
                    "lon": round(city.lon + rng.uniform(-0.08, 0.08), 6),
                },
            },
            "reported_at": now,
            "estimated_amount": est,
            "currency": "INR",
            "parties": [
                {"role": "INSURED", "name": self.fake.name(), "phone": self.fake.phone_number()},
                *(
                    [{"role": "THIRD_PARTY", "name": self.fake.name(), "phone": self.fake.phone_number()}]
                    if rng.random() < 0.3
                    else []
                ),
            ],
            "documents": [],
            "notes": [],
            "status_history": [{"status": "FNOL", "at": now, "by": "system"}],
            "payout_account_hash": rng.choice(self.ring_accounts)
            if fraud_type == "payout_ring"
            else bank_account_hash(f"{policy['customer_id']}-primary"),
            "created_at": now,
            "updated_at": now,
            "version": 1,
        }
        self.db.claims.insert_one(doc)
        if fraud_type:
            self.db.claims_ground_truth.insert_one({"_id": claim_id, "fraud_type": fraud_type, "at": now})
            self.stats[f"fraud_{fraud_type}"] += 1
        self.stats["fnol"] += 1
        return claim_id

    def progress_claim(self) -> None:
        rng, now = self.rng, utcnow()
        claim = next(
            iter(self.db.claims.aggregate([{"$match": {"status": {"$ne": "CLOSED"}}}, {"$sample": {"size": 1}}])),
            None,
        )
        if claim is None:
            return
        options = LIFECYCLE.get(claim["status"])
        if not options:
            return
        new_status = rng.choices(list(options), weights=list(options.values()))[0]
        update: dict = {
            "$set": {"status": new_status, "updated_at": now},
            "$inc": {"version": 1},
            "$push": {"status_history": {"status": new_status, "at": now, "by": self.fake.user_name()}},
        }
        if new_status == "ASSIGNED":
            update["$set"]["adjuster"] = {"id": new_id("ADJ"), "name": self.fake.name()}
            update["$push"]["documents"] = {"doc_id": new_id("DOC"), "type": "PHOTO", "uploaded_at": now}
        elif new_status == "UNDER_REVIEW":
            update["$set"]["reserve_amount"] = round(claim["estimated_amount"] * rng.uniform(0.8, 1.1), -2)
            update["$push"]["notes"] = {"at": now, "text": self.fake.sentence(nb_words=10)}
        elif new_status == "APPROVED":
            update["$set"]["approved_amount"] = round(claim["estimated_amount"] * rng.uniform(0.6, 1.0), -2)
        elif new_status == "PAID":
            update["$set"]["payout"] = {
                "payout_id": new_id("PAY"),
                "amount": claim.get("approved_amount", claim["estimated_amount"]),
                "bank_account_hash": claim["payout_account_hash"],
                "requested_at": now,
            }
        self.db.claims.find_one_and_update(
            {"_id": claim["_id"], "version": claim["version"]},  # optimistic concurrency
            update,
            return_document=ReturnDocument.AFTER,
        )
        self.stats[f"to_{new_status.lower()}"] += 1


def main(settings: Settings) -> None:
    app = ClaimsApp(settings)
    app.setup()
    Runner(settings.rate_per_s, settings.duration_s, settings.log_every_s).run(
        step=app.step, stats=lambda: dict(app.stats)
    )
