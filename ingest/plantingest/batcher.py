"""Accumulates rows between database writes. Pure logic, so it is unit-tested directly.

A batch is flushed when it reaches `max_rows`, or when its oldest row has waited
`max_wait_s`. That bounds both the number of round trips (throughput) and the extra
latency batching adds (at most max_wait_s).

Each message carries an ack token (connection generation, MQTT message id, QoS),
so the service can acknowledge exactly the messages whose rows were committed, and skip
acks for a connection that has since dropped (the broker redelivers those anyway).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

from .model import Row


@dataclass
class Batch:
    rows: list[Row] = field(default_factory=list)
    acks: list[tuple[int, int, int]] = field(default_factory=list)  # (generation, mid, qos)


class Batcher:
    """Thread-safe: MQTT's network thread adds, the main thread takes."""

    def __init__(self, max_rows: int, max_wait_s: float) -> None:
        if max_rows < 1 or max_wait_s <= 0:
            raise ValueError("max_rows must be >= 1 and max_wait_s > 0")
        self.max_rows = max_rows
        self.max_wait_s = max_wait_s
        self._lock = threading.Lock()
        self._batch = Batch()
        self._oldest: float | None = None

    def add(self, row: Row | None, ack: tuple[int, int, int], now: float) -> None:
        """row=None: an invalid message that still needs acknowledging (after the next flush)."""
        with self._lock:
            if row is not None:
                self._batch.rows.append(row)
            self._batch.acks.append(ack)
            if self._oldest is None:
                self._oldest = now

    def due(self, now: float) -> bool:
        with self._lock:
            if not self._batch.acks:
                return False
            return (len(self._batch.rows) >= self.max_rows
                    or now - self._oldest >= self.max_wait_s)

    def take(self) -> Batch:
        with self._lock:
            batch, self._batch, self._oldest = self._batch, Batch(), None
            return batch

    def put_back(self, batch: Batch, now: float) -> None:
        """Return a batch whose write failed, ahead of anything that arrived since."""
        with self._lock:
            self._batch = Batch(batch.rows + self._batch.rows, batch.acks + self._batch.acks)
            self._oldest = now

    def __len__(self) -> int:
        with self._lock:
            return len(self._batch.rows)
