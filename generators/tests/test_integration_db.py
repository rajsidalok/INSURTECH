"""Runs the database-backed generators against real PostgreSQL and MongoDB.

CI starts both as service containers. Locally: set PGHOST/PGUSER/PGPASSWORD/PGDATABASE and
MONGO_URI, then `pytest -m integration`.
"""

import os

import pytest

from insurtech_gen.claims_app import ClaimsApp
from insurtech_gen.config import ChaosSettings, Settings
from insurtech_gen.db import active_policies, mongo_db, pg_connect
from insurtech_gen.policy_admin import PolicyAdmin

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def settings():
    if not os.environ.get("PGHOST") or not os.environ.get("MONGO_URI"):
        pytest.skip("PGHOST and MONGO_URI not set")
    s = Settings()
    s.seed_customers = 150
    s.chaos = ChaosSettings(fraud_pct=30)
    return s


def test_policy_admin_seed_and_operations(settings):
    pas = PolicyAdmin(settings)
    pas.seed()
    pas.seed()  # idempotent: schema re-applies, no double seeding
    for _ in range(200):
        pas.step()
    assert pas.stats["errors"] == 0
    with pas.conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM customers")
        assert cur.fetchone()[0] >= 150
        cur.execute("SELECT count(*) FROM endorsements")
        assert cur.fetchone()[0] > 0
        cur.execute("SELECT count(DISTINCT status) FROM policies")
        assert cur.fetchone()[0] >= 2
        cur.execute("SELECT pubname FROM pg_publication")
        assert ("dbz_policy_admin",) in cur.fetchall()
    assert active_policies(pas.conn)


def test_claims_app_lifecycle(settings):
    db = mongo_db(settings)
    db.claims.drop()
    db.claims_ground_truth.drop()
    app = ClaimsApp(settings, db=db, pg_conn=pg_connect(settings))
    app.setup()
    for _ in range(400):
        app.step()
    statuses = set(db.claims.distinct("status"))
    assert {"FNOL", "ASSIGNED"} <= statuses
    assert db.claims.count_documents({"payout": {"$exists": True}}) > 0
    assert db.claims_ground_truth.count_documents({}) > 0
    sample = db.claims.find_one({"status_history.1": {"$exists": True}})
    assert sample["version"] >= 2


def test_migrate_is_idempotent(settings):
    from insurtech_gen import migrate

    migrate.main(settings)
    migrate.main(settings)
    conn = pg_connect(settings)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM brokers")
        assert cur.fetchone()[0] == 3
    assert "claims" in mongo_db(settings).list_collection_names()
