"""Shared run loop: steady rate, periodic stats, clean shutdown on SIGTERM (ECS stop)."""

from __future__ import annotations

import json
import logging
import signal
import time
from collections.abc import Callable

log = logging.getLogger("insurtech_gen")


class Runner:
    def __init__(self, rate_per_s: float, duration_s: float = 0.0, log_every_s: float = 30.0) -> None:
        self.interval = 1.0 / rate_per_s if rate_per_s > 0 else 1.0
        self.duration_s = duration_s
        self.log_every_s = log_every_s
        self.stopping = False
        signal.signal(signal.SIGTERM, self._stop)
        signal.signal(signal.SIGINT, self._stop)

    def _stop(self, *_: object) -> None:
        log.info("stop requested, draining")
        self.stopping = True

    def run(
        self,
        step: Callable[[], None],
        tick: Callable[[], None] | None = None,
        stats: Callable[[], dict] | None = None,
        on_stop: Callable[[], None] | None = None,
    ) -> None:
        """Call step() rate_per_s times a second; tick() every loop (e.g. release due events)."""
        start = last_log = time.monotonic()
        next_step = start
        while not self.stopping:
            now = time.monotonic()
            if self.duration_s and now - start >= self.duration_s:
                break
            if now >= next_step:
                step()
                next_step += self.interval
                if now - next_step > 5:  # fell far behind (slow DB?): don't burst to catch up
                    next_step = now
            if tick:
                tick()
            if stats and now - last_log >= self.log_every_s:
                log.info(json.dumps({"stats": stats()}, default=str))
                last_log = now
            time.sleep(max(0.0, min(0.05, next_step - time.monotonic())))
        if on_stop:
            on_stop()
        if stats:
            log.info(json.dumps({"final_stats": stats()}, default=str))
