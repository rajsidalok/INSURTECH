"""Telematics device simulator (Kinesis `telematics` stream).

A fleet of in-car devices drives around each vehicle's home city in trips. Every
device numbers its readings (`seq_no`), so downstream can detect gaps and disorder.
Delivery goes through the ChaosBuffer: tunnels (out-of-order), devices that come
back online hours later (late) and retries (duplicates).
"""

from __future__ import annotations

import logging
import math
import random
import uuid
from collections import Counter
from dataclasses import dataclass, field

from .chaos import ChaosBuffer
from .config import Settings
from .db import active_policies, pg_connect
from .model import home_city, iso, utcnow
from .runner import Runner
from .sinks import EventSink, KinesisSink, StdoutSink

log = logging.getLogger(__name__)

SPEED_LIMIT_KMH = 80.0


@dataclass
class Device:
    device_id: str
    vehicle_id: str
    policy_id: str
    lat: float
    lon: float
    seq_no: int = 0
    trip_id: str | None = None
    speed_kmh: float = 0.0
    heading: float = 0.0
    pings_left: int = 0
    rest_left: int = field(default=0)


class TelematicsFleet:
    def __init__(self, settings: Settings, vehicles: list[dict], sink: EventSink, rng=None) -> None:
        self.settings = settings
        self.rng = rng or random.Random(settings.seed + 2)
        self.sink = sink
        self.buffer = ChaosBuffer(settings.chaos, random.Random(settings.seed + 3))
        self.stats: Counter[str] = Counter()
        self.devices = []
        for v in vehicles[: settings.active_vehicles]:
            city = home_city(v["vehicle_id"])
            self.devices.append(
                Device(
                    device_id="DEV-" + v["vehicle_id"][4:],
                    vehicle_id=v["vehicle_id"],
                    policy_id=v["policy_id"],
                    lat=city.lat + self.rng.uniform(-0.05, 0.05),
                    lon=city.lon + self.rng.uniform(-0.05, 0.05),
                    rest_left=self.rng.randint(0, 20),
                )
            )
        if not self.devices:
            raise RuntimeError("no vehicles found: run policy-admin first")

    def _event(self, d: Device, event_type: str, accel_g: float = 0.0) -> dict:
        d.seq_no += 1
        return {
            "event_id": str(uuid.uuid4()),
            "event_type": event_type,
            "device_id": d.device_id,
            "vehicle_id": d.vehicle_id,
            "policy_id": d.policy_id,
            "trip_id": d.trip_id,
            "seq_no": d.seq_no,
            "event_time": iso(utcnow()),
            "lat": round(d.lat, 6),
            "lon": round(d.lon, 6),
            "speed_kmh": round(d.speed_kmh, 1),
            "heading_deg": round(d.heading, 1),
            "accel_g": round(accel_g, 2),
            "schema_version": 1,
        }

    def step(self) -> None:
        """One reading from one device (round-robin), so RATE_PER_S is the total event rate."""
        rng = self.rng
        d = self.devices[self.stats["steps"] % len(self.devices)]
        self.stats["steps"] += 1

        if d.trip_id is None:
            if d.rest_left > 0:
                d.rest_left -= 1
                return
            d.trip_id = "TRIP-" + uuid.uuid4().hex[:10].upper()
            d.pings_left = rng.randint(30, 300)
            d.heading = rng.uniform(0, 360)
            self._submit(self._event(d, "trip_start"))
            return

        if d.pings_left <= 0:
            d.speed_kmh = 0.0
            self._submit(self._event(d, "trip_end"))
            d.trip_id, d.rest_left = None, rng.randint(10, 60)
            return

        d.pings_left -= 1
        accel = rng.gauss(0, 0.12)
        d.speed_kmh = max(0.0, min(140.0, d.speed_kmh + accel * 35 + rng.uniform(-3, 4)))
        d.heading = (d.heading + rng.gauss(0, 15)) % 360
        km = d.speed_kmh * (5 / 3600)  # ~5 s between readings
        d.lat += (km / 111.0) * math.cos(math.radians(d.heading))
        d.lon += (km / (111.0 * math.cos(math.radians(d.lat)))) * math.sin(math.radians(d.heading))

        event_type = "ping"
        if accel < -0.3:
            event_type = "harsh_brake"
        elif accel > 0.3:
            event_type = "harsh_accel"
        elif d.speed_kmh > SPEED_LIMIT_KMH + 20:
            event_type = "speeding"
        self._submit(self._event(d, event_type, accel_g=accel))

    def _submit(self, event: dict) -> None:
        self.buffer.submit(event)
        self.stats[event["event_type"]] += 1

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
    vehicles = [p for p in active_policies(conn) if p["status"] == "ACTIVE"]
    conn.close()
    sink: EventSink = (
        KinesisSink(settings.kinesis_stream, partition_key="vehicle_id") if settings.kinesis_stream else StdoutSink()
    )
    fleet = TelematicsFleet(settings, vehicles, sink)
    Runner(settings.rate_per_s, settings.duration_s, settings.log_every_s).run(
        step=fleet.step, tick=fleet.flush, stats=fleet.report, on_stop=fleet.drain
    )
