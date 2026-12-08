"""One-off migration job: create source schemas before anything else starts.

Runs as an ECS task during `run-layer apply`, *before* the generators and the CDC
connectors. Debezium needs the Postgres publication to exist when it starts, and running
DDL once avoids generators racing each other on CREATE TABLE. This mirrors the usual
production pattern of a migrations step ahead of a deploy.
"""

from __future__ import annotations

import logging

from .claims_app import ensure_claims_collection
from .config import Settings
from .db import mongo_db, pg_connect
from .model import BROKERS
from .policy_admin import apply_schema

log = logging.getLogger(__name__)


def main(settings: Settings) -> None:
    conn = pg_connect(settings)
    apply_schema(conn)
    with conn.cursor() as cur:
        for b in BROKERS:
            cur.execute(
                "INSERT INTO brokers (broker_id, name, commission_pct) VALUES (%s,%s,%s) "
                "ON CONFLICT (broker_id) DO NOTHING",
                (b.broker_id, b.name, b.commission_pct),
            )
        cur.execute("SELECT pubname FROM pg_publication")
        pubs = [r[0] for r in cur.fetchall()]
    conn.commit()
    conn.close()
    log.info("postgres schema ready, publications=%s", pubs)

    if settings.mongo_uri or settings.mongo_secret_arn:
        ensure_claims_collection(mongo_db(settings))
        log.info("mongodb claims collection ready")
    log.info("migration complete")
