"""Parse and validate collector messages into database rows. Pure functions, no I/O."""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone

SIGNALS = ("temperature_c", "vibration_mm_s", "current_a", "speed_rpm")
SUPPORTED_SCHEMA = 1

MAX_INT4, MAX_INT8 = 2**31 - 1, 2**63 - 1  # the table's integer and bigint columns
MIN_MS = 946_684_800_000  # 2000-01-01
MAX_AHEAD_MS = 86_400_000


class InvalidMessage(ValueError):
    """The payload cannot be stored. It is counted and dropped, never retried."""


@dataclass(frozen=True)
class Row:
    time: datetime
    site: str
    machine: str
    boot_id: int
    seq: int
    sample_counter: int | None
    temperature_c: float | None
    vibration_mm_s: float | None
    current_a: float | None
    speed_rpm: float | None
    collected_at: datetime

    # Column order used by the INSERT; keep in step with the fields above.
    COLUMNS = ("time", "site", "machine", "boot_id", "seq", "sample_counter", *SIGNALS,
               "collected_at")

    def values(self) -> tuple:
        return tuple(getattr(self, c) for c in self.COLUMNS)


def _ms_to_dt(ms: object, field: str) -> datetime:
    # One row dated far ahead would also stop detection for its machine: every real sample
    # after it would look out of order.
    if (not isinstance(ms, int) or isinstance(ms, bool)
            or not MIN_MS <= ms <= time.time() * 1000 + MAX_AHEAD_MS):
        raise InvalidMessage(f"{field} must be epoch ms between 2000 and tomorrow")
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def _signal(value: object, name: str) -> float | None:
    if value is None:
        return None  # bad-quality reading: stored as NULL
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidMessage(f"signal {name} must be a number or null")
    try:
        number = float(value)
    except OverflowError:
        number = math.inf
    if not math.isfinite(number):
        raise InvalidMessage(f"signal {name} must be finite")
    return number


def _integer(value: object, name: str, limit: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= limit:
        raise InvalidMessage(f"{name} must be an integer from 0 to {limit}")
    return value


def parse_message(payload: bytes, topic: str | None = None) -> Row:
    try:
        msg = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise InvalidMessage(f"not JSON: {exc}") from exc
    if not isinstance(msg, dict):
        raise InvalidMessage("payload is not a JSON object")
    if msg.get("schema") != SUPPORTED_SCHEMA:
        raise InvalidMessage(f"unsupported schema {msg.get('schema')!r}")
    try:
        machine, site = msg["machine"], msg["site"]
        signals = msg["signals"]
        boot_id, seq = msg["boot_id"], msg["seq"]
    except KeyError as exc:
        raise InvalidMessage(f"missing field {exc}") from exc
    # isprintable() also rules out NUL and lone surrogates, which Postgres cannot store.
    if not all(isinstance(s, str) and s and s.isprintable() for s in (machine, site)):
        raise InvalidMessage("machine and site must be non-empty printable strings")
    if topic is not None and topic.split("/")[-2:-1] != [machine]:
        raise InvalidMessage(f"topic {topic} does not match machine {machine}")
    if not isinstance(signals, dict):
        raise InvalidMessage("signals must be an object")
    counter = msg.get("sample_counter")

    return Row(
        time=_ms_to_dt(msg.get("sample_ts_ms"), "sample_ts_ms"),
        site=site,
        machine=machine,
        boot_id=_integer(boot_id, "boot_id", MAX_INT8),
        seq=_integer(seq, "seq", MAX_INT8),
        sample_counter=(None if counter is None
                        else _integer(counter, "sample_counter", MAX_INT4)),
        # A signal missing from the payload is stored as NULL, like a bad-quality reading.
        **{name: _signal(signals.get(name), name) for name in SIGNALS},
        collected_at=_ms_to_dt(msg.get("collected_ts_ms"), "collected_ts_ms"),
    )
