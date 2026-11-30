"""Ephemeral latest-frame transport for a single visual run."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter, sleep
from typing import Protocol
from uuid import uuid4

FRAME_RETENTION = timedelta(seconds=60)


def frame_expired(finished_at: datetime | None) -> bool:
    if finished_at is None:
        return False
    # SQLite returns naive timestamps for the UTC values stored by the worker.
    return datetime.now(timezone.utc) >= finished_at.replace(tzinfo=timezone.utc) + FRAME_RETENTION


class FrameSink(Protocol):
    def publish(self, jpeg: bytes, sim_time_s: float) -> None: ...


def pace_to_deadline(deadline_s: float, *, clock=perf_counter, sleeper=sleep) -> None:
    remaining_s = deadline_s - clock()
    if remaining_s > 0:
        sleeper(remaining_s)


class LatestFrameSink:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.last_sim_time_s = 0.0
        self.frame_count = 0

    def publish(self, jpeg: bytes, sim_time_s: float) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_bytes(jpeg)
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)
        self.last_sim_time_s = sim_time_s
        self.frame_count += 1
