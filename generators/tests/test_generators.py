"""Generator logic with no databases: fake policy lists and in-memory sinks."""

import csv
import io
import random
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from insurtech_gen.bordereaux import BordereauxProducer, inr, render
from insurtech_gen.config import ChaosSettings, Settings
from insurtech_gen.model import BROKERS
from insurtech_gen.payment_gateway import PaymentGateway
from insurtech_gen.sinks import FileStore
from insurtech_gen.telematics import TelematicsFleet

NO_CHAOS = ChaosSettings(0, 0, 0, 0, 0, 0)


class ListSink:
    def __init__(self) -> None:
        self.events = []

    def send(self, events):
        self.events += events


def policies(n=50):
    today = date.today()
    return [
        {
            "policy_id": f"POL-{i:012d}",
            "customer_id": f"CUST-{i:012d}",
            "vehicle_id": f"VEH-{i:012d}",
            "status": "ACTIVE",
            "start_date": today - timedelta(days=40),
            "end_date": today + timedelta(days=325),
            "annual_premium": Decimal("24000.00"),
            "payment_frequency": "MONTHLY" if i % 2 else "ANNUAL",
            "channel": "DIRECT_WEB",
            "broker_id": None,
            "value_amount": Decimal("900000"),
        }
        for i in range(n)
    ]


def settings(**kw):
    s = Settings()
    s.chaos = kw.pop("chaos", NO_CHAOS)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def test_telematics_trips_and_sequence_numbers():
    sink = ListSink()
    fleet = TelematicsFleet(settings(active_vehicles=10), policies(), sink, rng=random.Random(1))
    for _ in range(5000):
        fleet.step()
        fleet.flush()
    events = sink.events
    assert {"trip_start", "ping", "trip_end"} <= {e["event_type"] for e in events}
    by_device = {}
    for e in events:
        by_device.setdefault(e["device_id"], []).append(e["seq_no"])
    for seqs in by_device.values():
        assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)  # no chaos: strictly ordered
    required = {"event_id", "vehicle_id", "event_time", "sent_at", "lat", "lon", "speed_kmh", "seq_no"}
    assert all(required <= e.keys() for e in events)


def test_payment_events_and_lifecycle():
    sink = ListSink()
    gw = PaymentGateway(settings(), policies(), sink, rng=random.Random(3))
    for _ in range(2000):
        gw.step()
        gw.flush()
    types = {e["event_type"] for e in sink.events}
    assert {"payment.authorized", "payment.captured", "payment.failed", "refund.processed"} <= types
    by_payment = {}
    for e in sink.events:
        by_payment.setdefault(e["payment_id"], []).append(e["event_type"])
    # Every capture/failure belongs to a payment that was authorized.
    for evs in by_payment.values():
        if "payment.captured" in evs or "payment.failed" in evs:
            assert "payment.authorized" in evs
    assert len({e["event_id"] for e in sink.events}) == len(sink.events)


def test_payment_duplicates_share_event_id():
    sink = ListSink()
    gw = PaymentGateway(
        settings(chaos=ChaosSettings(0, 0, 0, 0, duplicate_pct=50, fraud_pct=0)), policies(), sink, rng=random.Random(5)
    )
    for _ in range(200):
        gw.step()
    gw.drain()
    ids = [e["event_id"] for e in sink.events]
    assert len(ids) > len(set(ids))


def test_inr_grouping():
    assert inr(Decimal("1234567.5")) == "₹12,34,567.50"
    assert inr(Decimal("999")) == "₹999.00"
    assert inr(Decimal("100000")) == "₹1,00,000.00"


def rows():
    return [
        {
            "policy_number": f"MTR/2026/{i:07d}",
            "full_name": "Asha Rao",
            "start_date": date(2026, 12, 1),
            "end_date": date(2027, 11, 30),
            "premium": Decimal("23456.78"),
            "commission": Decimal("2932.10"),
            "status": "ACTIVE",
            "version": 1,
        }
        for i in range(3)
    ]


def test_bordereau_layouts_differ_and_parse():
    period = datetime(2026, 12, 7, 8, 0, tzinfo=UTC)
    shield, coverwise, apex = (render(b, rows(), period).decode() for b in BROKERS)

    r = list(csv.DictReader(io.StringIO(shield)))
    assert r[0]["Inception Date"] == "01/12/2026" and r[0]["Gross Premium"] == "₹23,456.78"

    r = list(csv.DictReader(io.StringIO(coverwise), delimiter="|"))
    assert r[0]["start_date"] == "2026-12-01" and r[0]["txn_type"] == "NEW"

    lines = apex.splitlines()
    assert lines[0].startswith("Apex Underwriting MGA")
    r = list(csv.DictReader(io.StringIO("\n".join(lines[1:])), delimiter=";"))
    assert r[0]["PREMIUM_PAISE"] == "2345678" and r[0]["POLICY_NO"].strip() == "MTR/2026/0000000"
    assert r[-1]["POLICY_NO"] == "TOTAL" and r[-1]["PREMIUM_PAISE"] == str(2345678 * 3)


def test_bordereaux_producer_writes_one_file_per_broker(tmp_path):
    class FakeConn:
        def cursor(self):
            raise AssertionError("fetch is stubbed")

        def commit(self):
            pass

    p = BordereauxProducer(settings(), FileStore(str(tmp_path)), conn=FakeConn(), rng=random.Random(2))
    p.fetch = lambda broker_id, since, until: rows()
    now = datetime(2026, 12, 7, 8, 0, tzinfo=UTC)
    written = p.produce(now - timedelta(minutes=15), now)
    assert len(written) == 3
    assert {path.split("broker=")[1].split("/")[0] for path in written} == {"BRK001", "BRK002", "BRK003"}
