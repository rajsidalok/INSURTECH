"""Database connections. Credentials come from Secrets Manager in AWS, env vars locally."""

from __future__ import annotations

import os

from .config import Settings, load_secret_json


def pg_connect(settings: Settings):
    import psycopg

    if settings.pg_secret_arn:
        s = load_secret_json(settings.pg_secret_arn)
        return psycopg.connect(
            host=s["host"],
            port=int(s.get("port", 5432)),
            dbname=s.get("dbname", "policyadmin"),
            user=s["username"],
            password=s["password"],
            sslmode="require",
            application_name=f"gen-{settings.generator}",
        )
    # libpq reads PGHOST, PGPORT, PGDATABASE, PGUSER, PGPASSWORD
    return psycopg.connect(application_name=f"gen-{settings.generator}")


def mongo_db(settings: Settings):
    from pymongo import MongoClient

    uri = settings.mongo_uri
    if not uri and settings.mongo_secret_arn:
        uri = load_secret_json(settings.mongo_secret_arn)["uri"]
    uri = uri or os.environ.get("MONGO_URI", "mongodb://localhost:27017")
    return MongoClient(uri, appname=f"gen-{settings.generator}")[settings.mongo_db]


def active_policies(conn, limit: int = 5000) -> list[dict]:
    """Read-only lookup other generators use, like an app calling the policy API."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT p.policy_id, p.customer_id, p.vehicle_id, p.status, p.start_date, p.end_date,
                   p.annual_premium, p.payment_frequency, p.channel, p.broker_id, v.value_amount
            FROM policies p JOIN vehicles v USING (vehicle_id)
            WHERE p.status IN ('ACTIVE', 'CANCELLED', 'LAPSED')
            ORDER BY p.updated_at DESC
            LIMIT %s
            """,
            (limit,),
        )
        cols = [c.name for c in cur.description]
        return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
