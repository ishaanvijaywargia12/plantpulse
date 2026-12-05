"""Parse and validate collector messages into database rows. Pure functions, no I/O."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone

SIGNALS = ("temperature_c", "vibration_mm_s", "current_a", "speed_rpm")
SUPPORTED_SCHEMA = 1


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
    if not isinstance(ms, int) or isinstance(ms, bool) or ms <= 0:
        raise InvalidMessage(f"{field} must be a positive integer (epoch ms)")
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def _signal(value: object, name: str) -> float | None:
    if value is None:
        return None  # bad-quality reading: stored as NULL
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidMessage(f"signal {name} must be a number or null")
    return float(value)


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
    if not (isinstance(machine, str) and machine and isinstance(site, str) and site):
        raise InvalidMessage("machine and site must be non-empty strings")
    if topic is not None and topic.split("/")[-2:-1] != [machine]:
        raise InvalidMessage(f"topic {topic} does not match machine {machine}")
    if not isinstance(signals, dict):
        raise InvalidMessage("signals must be an object")
    for key in ("boot_id", "seq"):
        v = msg[key]
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            raise InvalidMessage(f"{key} must be a non-negative integer")
    counter = msg.get("sample_counter")
    if counter is not None and (not isinstance(counter, int) or isinstance(counter, bool)):
        raise InvalidMessage("sample_counter must be an integer")

    return Row(
        time=_ms_to_dt(msg.get("sample_ts_ms"), "sample_ts_ms"),
        site=site,
        machine=machine,
        boot_id=boot_id,
        seq=seq,
        sample_counter=counter,
        # A signal missing from the payload is stored as NULL, like a bad-quality reading.
        **{name: _signal(signals.get(name), name) for name in SIGNALS},
        collected_at=_ms_to_dt(msg.get("collected_ts_ms"), "collected_ts_ms"),
    )
