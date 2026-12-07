"""Delivery chaos: makes streams misbehave the way real ones do, on purpose and measurably.

Every event gets an `event_time` when it happens. The buffer then decides *when* it is
actually delivered:

- on time:       released immediately
- out of order:  held for a random 1..max_disorder_s, so later events overtake it
- late:          held for late_delay_s, i.e. after a typical streaming watermark has passed
- duplicate:     released twice with the same event_id (producer or webhook retry)

`sent_at` is stamped on release, so downstream can measure disorder and end-to-end latency.
"""

from __future__ import annotations

import heapq
import itertools
import random
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .config import ChaosSettings
from .model import iso, utcnow


@dataclass(order=True)
class _Pending:
    release_at: float
    seq: int
    event: dict = field(compare=False)
    kind: str = field(compare=False)


class ChaosBuffer:
    def __init__(
        self,
        settings: ChaosSettings,
        rng: random.Random | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self.rng = rng or random.Random()
        self.clock = clock
        self._heap: list[_Pending] = []
        self._seq = itertools.count()
        self.stats: Counter[str] = Counter()

    def _hold(self, event: dict, delay_s: float, kind: str) -> None:
        heapq.heappush(self._heap, _Pending(self.clock() + delay_s, next(self._seq), event, kind))

    def submit(self, event: dict) -> None:
        """Queue an event for delivery according to the chaos settings."""
        s, roll = self.settings, self.rng.uniform(0, 100)
        if roll < s.late_pct:
            kind, delay = "late", s.late_delay_s
        elif roll < s.late_pct + s.out_of_order_pct:
            kind, delay = "out_of_order", self.rng.uniform(1.0, max(1.0, s.max_disorder_s))
        else:
            kind, delay = "on_time", 0.0
        self._hold(event, delay, kind)
        if self.rng.uniform(0, 100) < s.duplicate_pct:
            # The retry lands a little after the original, as a real retry would.
            self._hold(dict(event), delay + self.rng.uniform(0.2, 5.0), "duplicate")
        self.stats["submitted"] += 1

    def due(self) -> list[dict[str, Any]]:
        """Pop every event whose release time has come, stamping sent_at."""
        now, out = self.clock(), []
        while self._heap and self._heap[0].release_at <= now:
            item = heapq.heappop(self._heap)
            event = dict(item.event)
            event["sent_at"] = iso(utcnow())
            out.append(event)
            self.stats[item.kind] += 1
        return out

    def drain(self) -> list[dict[str, Any]]:
        """Release everything immediately (used on shutdown so nothing is silently lost)."""
        for item in self._heap:
            item.release_at = 0.0
        heapq.heapify(self._heap)
        return self.due()

    def __len__(self) -> int:
        return len(self._heap)
