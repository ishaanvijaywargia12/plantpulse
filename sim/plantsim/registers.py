"""Holding-register layout shared by every simulated machine.

The C++ collector's config (collector/config/collector.json) must match this table.

    address  name               type     scale   meaning
    0..3     sample_ts_ms       u64      1       sample time, epoch ms, word 0 = most significant
    4        sample_counter     u16      1       increments every simulator tick, wraps at 65536
    10       temperature_c      u16      0.01    bearing/winding temperature
    11       vibration_mm_s     u16      0.01    vibration velocity RMS (ISO 10816 style)
    12       current_a          u16      0.01    motor phase current
    13       speed_rpm          u16      1       shaft speed

A raw value of 0xFFFF means "sensor fault" (bad quality). Real PLCs often use an
out-of-range code like this instead of a separate quality bit.
"""

from __future__ import annotations

from dataclasses import dataclass

SENSOR_FAULT = 0xFFFF
BLOCK_SIZE = 14  # registers 0..13

TS_ADDRESS = 0
COUNTER_ADDRESS = 4


@dataclass(frozen=True)
class SignalRegister:
    name: str
    address: int
    scale: float


SIGNALS: tuple[SignalRegister, ...] = (
    SignalRegister("temperature_c", 10, 0.01),
    SignalRegister("vibration_mm_s", 11, 0.01),
    SignalRegister("current_a", 12, 0.01),
    SignalRegister("speed_rpm", 13, 1.0),
)
SIGNAL_NAMES = tuple(s.name for s in SIGNALS)


def encode_value(value: float | None, scale: float) -> int:
    """Scale an engineering value into a u16 register. None encodes a sensor fault.

    Values are clamped to 0..0xFFFE so a real reading can never collide with the sentinel.
    """
    if value is None:
        return SENSOR_FAULT
    raw = round(value / scale)
    return max(0, min(SENSOR_FAULT - 1, raw))


def encode_u64(value: int) -> list[int]:
    """Split a u64 into four u16 words, most significant first (big-endian word order)."""
    return [(value >> shift) & 0xFFFF for shift in (48, 32, 16, 0)]


def encode_block(sample_ts_ms: int, counter: int, signals: dict[str, float | None]) -> list[int]:
    """Build the full register block (addresses 0..BLOCK_SIZE-1) for one machine."""
    block = [0] * BLOCK_SIZE
    block[TS_ADDRESS:TS_ADDRESS + 4] = encode_u64(sample_ts_ms)
    block[COUNTER_ADDRESS] = counter & 0xFFFF
    for sig in SIGNALS:
        block[sig.address] = encode_value(signals.get(sig.name), sig.scale)
    return block
