"""Policy administration system simulator (PostgreSQL).

Seeds a book of business, then keeps changing it the way a real PAS does:
new business, endorsements, address changes, renewals, cancellations and lapses.
Every change is an ordinary SQL transaction, so Debezium CDC sees real WAL changes.
"""

from __future__ import annotations

import logging
import random
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from importlib import resources

from faker import Faker

from .config import Settings
from .db import pg_connect
from .model import BROKERS, CHANNELS, CITIES, COVERAGES, PRODUCTS, VEHICLES, new_id
from .runner import Runner

log = logging.getLogger(__name__)

# Relative weights of the operations the PAS performs once seeded.
OPERATIONS = {
    "new_business": 40,
    "endorsement": 20,
    "address_change": 15,
    "renewal": 10,
    "cancellation": 8,
    "lapse": 7,
}


def apply_schema(conn) -> None:
    sql = resources.files("insurtech_gen").joinpath("sql/policy_admin.sql").read_text()
    with conn.cursor() as cur:
        cur.execute(sql)
    conn.commit()


def price(product: str, vehicle_value: float, risk_zone: int, rng: random.Random) -> Decimal:
    base = {"MOTOR_COMPREHENSIVE": 0.028, "MOTOR_THIRD_PARTY": 0.008, "MOTOR_OWN_DAMAGE": 0.022}[product]
    premium = vehicle_value * base * (0.85 + 0.08 * risk_zone) * rng.uniform(0.9, 1.1)
    return Decimal(str(round(premium, 2)))


class PolicyAdmin:
    def __init__(self, settings: Settings, conn=None) -> None:
        self.settings = settings
        self.rng = random.Random(settings.seed)
        self.fake = Faker("en_IN")
        self.fake.seed_instance(settings.seed)
        self.conn = conn or pg_connect(settings)
        self.stats: Counter[str] = Counter()

    # ---------- seeding ----------
    def seed(self) -> None:
        apply_schema(self.conn)
        with self.conn.cursor() as cur:
            for b in BROKERS:
                cur.execute(
                    "INSERT INTO brokers (broker_id, name, commission_pct) VALUES (%s,%s,%s) "
                    "ON CONFLICT (broker_id) DO NOTHING",
                    (b.broker_id, b.name, b.commission_pct),
                )
            cur.execute("SELECT count(*) FROM customers")
            existing = cur.fetchone()[0]
        self.conn.commit()
        to_create = max(0, self.settings.seed_customers - existing)
        for i in range(to_create):
            # Spread start dates over the past year so renewals/claims have history.
            self._new_business(start=date.today() - timedelta(days=self.rng.randint(0, 360)))
            if i % 500 == 499:
                self.conn.commit()
        self.conn.commit()
        log.info("seeded %d customers (had %d)", to_create, existing)

    # ---------- operations ----------
    def step(self) -> None:
        op = self.rng.choices(list(OPERATIONS), weights=list(OPERATIONS.values()))[0]
        try:
            getattr(self, f"_{op}")()
            self.conn.commit()
            self.stats[op] += 1
        except Exception:
            self.conn.rollback()
            self.stats["errors"] += 1
            log.exception("operation %s failed", op)

    def _new_business(self, start: date | None = None) -> str:
        rng, fake = self.rng, self.fake
        city = rng.choice(CITIES)
        customer_id, vehicle_id, policy_id = new_id("CUST"), new_id("VEH"), new_id("POL")
        make = rng.choice(list(VEHICLES))
        models, typical_value = VEHICLES[make]
        year = rng.randint(date.today().year - 10, date.today().year)
        value = round(typical_value * rng.uniform(0.7, 1.3) * (0.92 ** (date.today().year - year)), -3)
        product = rng.choices(PRODUCTS, weights=(70, 20, 10))[0]
        channel = rng.choices(CHANNELS, weights=(30, 25, 35, 10))[0]
        broker_id = rng.choice(BROKERS).broker_id if channel == "BROKER" else None
        # Some brand-new policies start within the last week: the classic early-claim fraud window.
        start = start or date.today() - timedelta(days=rng.choice((0, 0, 1, 2, 3, 5, 14, 30)))
        premium = price(product, value, city.risk_zone, rng)

        with self.conn.cursor() as cur:
            cur.execute(
                "INSERT INTO customers (customer_id, full_name, date_of_birth, email, phone, address_line, city,"
                " postcode) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    customer_id,
                    fake.name(),
                    fake.date_of_birth(minimum_age=19, maximum_age=75),
                    fake.email(),
                    fake.phone_number(),
                    fake.street_address(),
                    city.name,
                    f"{city.postcode_prefix}{rng.randint(1, 99):03d}",
                ),
            )
            cur.execute(
                "INSERT INTO vehicles (vehicle_id, customer_id, registration_no, vin, make, model,"
                " manufacture_year, value_amount) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    vehicle_id,
                    customer_id,
                    fake.license_plate() if hasattr(fake, "license_plate") else new_id("REG"),
                    fake.bothify("MA3??#########?##").upper(),
                    make,
                    rng.choice(models),
                    year,
                    value,
                ),
            )
            cur.execute(
                "INSERT INTO policies (policy_id, policy_number, customer_id, vehicle_id, product, channel,"
                " broker_id, status, start_date, end_date, annual_premium, sum_insured, payment_frequency)"
                " VALUES (%s,%s,%s,%s,%s,%s,%s,'ACTIVE',%s,%s,%s,%s,%s)",
                (
                    policy_id,
                    f"MTR/{start:%Y}/{policy_id[4:]}",  # unique even after a restart re-seeds the RNG
                    customer_id,
                    vehicle_id,
                    product,
                    channel,
                    broker_id,
                    start,
                    start + timedelta(days=364),
                    premium,
                    value,
                    rng.choices(("ANNUAL", "MONTHLY"), weights=(60, 40))[0],
                ),
            )
            for code in COVERAGES[product]:
                cur.execute(
                    "INSERT INTO coverages (policy_id, coverage_code, limit_amount, deductible) VALUES (%s,%s,%s,%s)",
                    (
                        policy_id,
                        code,
                        value if code != "THIRD_PARTY_LIABILITY" else 750_000,
                        rng.choice((0, 1000, 2500)),
                    ),
                )
        return policy_id

    def _random_policy(self, status: str = "ACTIVE") -> tuple | None:
        with self.conn.cursor() as cur:
            # TABLESAMPLE keeps this cheap on a large table; fall back to ORDER BY random() if empty.
            cur.execute(
                "SELECT policy_id, customer_id, annual_premium, end_date FROM policies TABLESAMPLE SYSTEM (5)"
                " WHERE status = %s LIMIT 1",
                (status,),
            )
            row = cur.fetchone()
            if row is None:
                cur.execute(
                    "SELECT policy_id, customer_id, annual_premium, end_date FROM policies WHERE status = %s"
                    " ORDER BY random() LIMIT 1",
                    (status,),
                )
                row = cur.fetchone()
        return row

    def _endorsement(self) -> None:
        row = self._random_policy()
        if not row:
            return
        policy_id, _, premium, _ = row
        etype = self.rng.choice(("ADD_COVER", "CHANGE_VEHICLE_VALUE", "ADD_DRIVER", "REMOVE_COVER"))
        delta = Decimal(str(round(float(premium) * self.rng.uniform(-0.08, 0.15), 2)))
        with self.conn.cursor() as cur:
            cur.execute(
                "INSERT INTO endorsements (endorsement_id, policy_id, endorsement_type, premium_delta, effective_date)"
                " VALUES (%s,%s,%s,%s,%s)",
                (new_id("END"), policy_id, etype, delta, date.today()),
            )
            cur.execute(
                "UPDATE policies SET annual_premium = annual_premium + %s, version = version + 1 WHERE policy_id = %s",
                (delta, policy_id),
            )

    def _address_change(self) -> None:
        row = self._random_policy()
        if not row:
            return
        city = self.rng.choice(CITIES)
        with self.conn.cursor() as cur:
            cur.execute(
                "UPDATE customers SET address_line = %s, city = %s, postcode = %s WHERE customer_id = %s",
                (
                    self.fake.street_address(),
                    city.name,
                    f"{city.postcode_prefix}{self.rng.randint(1, 99):03d}",
                    row[1],
                ),
            )

    def _renewal(self) -> None:
        row = self._random_policy()
        if not row:
            return
        policy_id, _, premium, end_date = row
        uplift = Decimal(str(round(float(premium) * self.rng.uniform(0.0, 0.12), 2)))
        with self.conn.cursor() as cur:
            cur.execute(
                "UPDATE policies SET end_date = %s, annual_premium = annual_premium + %s, version = version + 1"
                " WHERE policy_id = %s",
                (end_date + timedelta(days=365), uplift, policy_id),
            )

    def _cancellation(self) -> None:
        row = self._random_policy()
        if not row:
            return
        reason = self.rng.choice(("CUSTOMER_REQUEST", "VEHICLE_SOLD", "NON_DISCLOSURE", "DUPLICATE_POLICY"))
        with self.conn.cursor() as cur:
            cur.execute(
                "UPDATE policies SET status = 'CANCELLED', cancel_reason = %s, version = version + 1"
                " WHERE policy_id = %s",
                (reason, row[0]),
            )

    def _lapse(self) -> None:
        row = self._random_policy()
        if not row:
            return
        with self.conn.cursor() as cur:
            cur.execute(
                "UPDATE policies SET status = 'LAPSED', cancel_reason = 'NON_PAYMENT', version = version + 1"
                " WHERE policy_id = %s",
                (row[0],),
            )


def main(settings: Settings) -> None:
    pas = PolicyAdmin(settings)
    pas.seed()
    Runner(settings.rate_per_s, settings.duration_s, settings.log_every_s).run(
        step=pas.step, stats=lambda: dict(pas.stats)
    )
