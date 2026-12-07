"""Shared, deterministic reference data so every generator agrees on the same world.

Example: a vehicle's home city is derived from its id, so the telematics simulator
drives it around that city and the claims simulator reports legitimate losses nearby
(and fraudulent ones far away) without the two talking to each other.
"""

from __future__ import annotations

import hashlib
import math
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True)
class City:
    name: str
    postcode_prefix: str
    lat: float
    lon: float
    risk_zone: int  # 1 (low) .. 5 (high), used for pricing and reference data


CITIES: tuple[City, ...] = (
    City("Mumbai", "400", 19.0760, 72.8777, 5),
    City("Delhi", "110", 28.6139, 77.2090, 5),
    City("Bengaluru", "560", 12.9716, 77.5946, 4),
    City("Hyderabad", "500", 17.3850, 78.4867, 3),
    City("Chennai", "600", 13.0827, 80.2707, 4),
    City("Pune", "411", 18.5204, 73.8567, 3),
    City("Kolkata", "700", 22.5726, 88.3639, 4),
    City("Ahmedabad", "380", 23.0225, 72.5714, 2),
    City("Jaipur", "302", 26.9124, 75.7873, 2),
    City("Kochi", "682", 9.9312, 76.2673, 1),
)

# make -> (models, typical value in INR)
VEHICLES: dict[str, tuple[tuple[str, ...], int]] = {
    "Maruti Suzuki": (("Swift", "Baleno", "Brezza", "Dzire"), 800_000),
    "Hyundai": (("i20", "Creta", "Venue", "Verna"), 1_100_000),
    "Tata": (("Nexon", "Punch", "Harrier", "Tiago"), 950_000),
    "Mahindra": (("XUV700", "Thar", "Scorpio-N", "XUV300"), 1_600_000),
    "Toyota": (("Innova Crysta", "Fortuner", "Glanza", "Hyryder"), 2_000_000),
    "Kia": (("Seltos", "Sonet", "Carens"), 1_300_000),
}

PRODUCTS = ("MOTOR_COMPREHENSIVE", "MOTOR_THIRD_PARTY", "MOTOR_OWN_DAMAGE")

COVERAGES: dict[str, tuple[str, ...]] = {
    "MOTOR_COMPREHENSIVE": ("OWN_DAMAGE", "THIRD_PARTY_LIABILITY", "PERSONAL_ACCIDENT", "ZERO_DEP"),
    "MOTOR_THIRD_PARTY": ("THIRD_PARTY_LIABILITY",),
    "MOTOR_OWN_DAMAGE": ("OWN_DAMAGE", "ZERO_DEP"),
}


@dataclass(frozen=True)
class Broker:
    broker_id: str
    name: str
    commission_pct: float
    layout: str  # which bordereau file layout this broker sends


BROKERS: tuple[Broker, ...] = (
    Broker("BRK001", "Shield Insurance Brokers", 12.5, "shield_csv"),
    Broker("BRK002", "CoverWise Distribution", 10.0, "coverwise_pipe"),
    Broker("BRK003", "Apex Underwriting MGA", 15.0, "apex_semicolon"),
)

CHANNELS = ("DIRECT_WEB", "DIRECT_APP", "BROKER", "AGENT")


def stable_int(key: str) -> int:
    """Deterministic integer from a string (Python's hash() is salted per process)."""
    return int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big")


def home_city(vehicle_id: str) -> City:
    return CITIES[stable_int(vehicle_id) % len(CITIES)]


def other_city(vehicle_id: str) -> City:
    """A city that is not the vehicle's home city: used for location-mismatch fraud."""
    offset = 1 + stable_int("other:" + vehicle_id) % (len(CITIES) - 1)
    return CITIES[(CITIES.index(home_city(vehicle_id)) + offset) % len(CITIES)]


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def bank_account_hash(raw_account: str) -> str:
    """Payment systems never pass raw account numbers around; we hash like a tokenizer would."""
    return "acct_" + hashlib.sha256(raw_account.encode()).hexdigest()[:20]


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12].upper()}"


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
