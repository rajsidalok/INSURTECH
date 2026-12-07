import random

from insurtech_gen.chaos import ChaosBuffer
from insurtech_gen.config import ChaosSettings


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def run(settings: ChaosSettings, n: int = 20_000):
    clock = FakeClock()
    buf = ChaosBuffer(settings, random.Random(7), clock)
    delivered = []
    for i in range(n):
        buf.submit({"event_id": i})
        clock.t += 0.01
        delivered += buf.due()
    clock.t += 10_000
    delivered += buf.due()
    return buf, delivered


def test_no_chaos_preserves_order_and_count():
    buf, out = run(ChaosSettings(0, 0, 0, 0, 0, 0), 1000)
    assert [e["event_id"] for e in out] == list(range(1000))
    assert buf.stats["on_time"] == 1000
    assert all("sent_at" in e for e in out)


def test_rates_match_settings():
    s = ChaosSettings(out_of_order_pct=5, max_disorder_s=30, late_pct=1, late_delay_s=600, duplicate_pct=2)
    buf, out = run(s)
    n = buf.stats["submitted"]
    assert abs(buf.stats["out_of_order"] / n - 0.05) < 0.01
    assert abs(buf.stats["late"] / n - 0.01) < 0.005
    assert abs(buf.stats["duplicate"] / n - 0.02) < 0.006
    # Nothing is lost: every event arrives at least once, duplicates on top.
    assert {e["event_id"] for e in out} == set(range(n))
    assert len(out) == n + buf.stats["duplicate"]


def test_disorder_actually_happens():
    _, out = run(ChaosSettings(out_of_order_pct=10, max_disorder_s=5, late_pct=0, duplicate_pct=0), 2000)
    ids = [e["event_id"] for e in out]
    inversions = sum(1 for a, b in zip(ids, ids[1:], strict=False) if a > b)
    assert inversions > 50


def test_drain_releases_everything():
    clock = FakeClock()
    buf = ChaosBuffer(ChaosSettings(late_pct=100, late_delay_s=3600, duplicate_pct=0), random.Random(1), clock)
    for i in range(10):
        buf.submit({"event_id": i})
    assert buf.due() == []
    assert len(buf.drain()) == 10
    assert len(buf) == 0
