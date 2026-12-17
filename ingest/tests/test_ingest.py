import json
import os
import uuid

import pytest

from plantingest.batcher import Batcher
from plantingest.model import InvalidMessage, parse_message


def payload(**overrides):
    msg = {"schema": 1, "site": "blr-plant-1", "machine": "pump-01", "boot_id": 1_700_000_000_000,
           "seq": 7, "sample_ts_ms": 1_796_000_000_123, "sample_counter": 42,
           "collected_ts_ms": 1_796_000_000_150,
           "signals": {"temperature_c": 55.24, "vibration_mm_s": None, "current_a": 15, "speed_rpm": 2950}}
    msg.update(overrides)
    return json.dumps(msg).encode()


TOPIC = "plantpulse/blr-plant-1/pump-01/telemetry"


# ---- parsing -----------------------------------------------------------------------------

def test_parses_valid_message():
    row = parse_message(payload(), TOPIC)
    assert row.machine == "pump-01" and row.seq == 7 and row.boot_id == 1_700_000_000_000
    assert row.time.timestamp() == pytest.approx(1_796_000_000.123)
    assert (row.collected_at - row.time).total_seconds() == pytest.approx(0.027)
    assert row.temperature_c == 55.24
    assert row.vibration_mm_s is None  # bad quality stays NULL
    assert row.current_a == 15.0 and isinstance(row.current_a, float)
    assert len(row.values()) == len(row.COLUMNS)


def test_missing_signal_is_null():
    row = parse_message(payload(signals={"temperature_c": 50.0}), TOPIC)
    assert row.speed_rpm is None


@pytest.mark.parametrize("bad", [
    b"not json",
    b"[1, 2]",
    payload(schema=2),
    payload(seq=-1),
    payload(seq=True),
    payload(boot_id="x"),
    payload(sample_ts_ms=None),
    payload(machine=""),
    payload(signals=[1]),
    payload(signals={"temperature_c": "hot"}),
    payload(signals={"temperature_c": float("inf")}),
    payload(signals={"temperature_c": 10**400}),
    payload(sample_counter=2**31),
    payload(seq=2**63),
    payload(site="a\x00b"),
    payload(site="\ud800"),
    payload(sample_ts_ms=10**17),             # beyond what datetime can hold
    payload(collected_ts_ms=4_000_000_000_000),  # the year 2096
])
def test_rejects_invalid(bad):
    with pytest.raises(InvalidMessage):
        parse_message(bad, TOPIC)


def test_rejects_topic_machine_mismatch():
    with pytest.raises(InvalidMessage):
        parse_message(payload(), "plantpulse/blr-plant-1/motor-01/telemetry")


def test_no_payload_can_stop_the_network_thread():
    from types import SimpleNamespace

    from plantingest.service import IngestService, Settings

    service = IngestService(Settings())
    for bad in (b"[" * 200_000, b"\xff", payload(sample_ts_ms=10**17)):
        service._on_message(None, None, SimpleNamespace(payload=bad, topic=TOPIC, mid=1, qos=1))
    batch = service.batcher.take()
    assert batch.rows == [] and len(batch.acks) == 3  # dropped, and acknowledged


# ---- batching ----------------------------------------------------------------------------

ROW = parse_message(payload(), TOPIC)


def test_flushes_on_size_or_age():
    b = Batcher(max_rows=3, max_wait_s=0.2)
    assert not b.due(0.0)
    b.add(ROW, (1, 1, 1), now=0.0)
    b.add(ROW, (1, 2, 1), now=0.05)
    assert not b.due(0.1)
    assert b.due(0.2)  # oldest row waited max_wait_s
    b.add(ROW, (1, 3, 1), now=0.1)
    assert b.due(0.1)  # reached max_rows
    batch = b.take()
    assert len(batch.rows) == 3 and [a[1] for a in batch.acks] == [1, 2, 3]
    assert len(b) == 0 and not b.due(10.0)


def test_invalid_messages_are_acked_but_not_stored():
    b = Batcher(max_rows=10, max_wait_s=0.1)
    b.add(None, (1, 9, 1), now=0.0)
    assert b.due(0.2)
    batch = b.take()
    assert batch.rows == [] and batch.acks == [(1, 9, 1)]


def test_failed_batch_goes_back_in_front():
    b = Batcher(max_rows=100, max_wait_s=0.1)
    b.add(ROW, (1, 1, 1), now=0.0)
    failed = b.take()
    b.add(ROW, (1, 2, 1), now=0.05)
    b.put_back(failed, now=0.06)
    assert [a[1] for a in b.take().acks] == [1, 2]


# ---- database (integration; runs only with PLANTPULSE_TEST_DSN, see Makefile) ---------

@pytest.mark.skipif("PLANTPULSE_TEST_DSN" not in os.environ, reason="needs TimescaleDB")
def test_writer_is_idempotent_and_keeps_nulls():
    import psycopg

    from plantingest.db import TelemetryWriter

    machine = f"itest-{uuid.uuid4().hex[:8]}"
    rows = [parse_message(payload(machine=machine, seq=i), None) for i in range(5)]
    writer = TelemetryWriter(os.environ["PLANTPULSE_TEST_DSN"])
    try:
        assert writer.write(rows) == 5
        assert writer.write(rows) == 0  # redelivery: all duplicates
        assert writer.write(rows[:2] + [parse_message(payload(machine=machine, seq=5), None)]) == 1
        with psycopg.connect(os.environ["PLANTPULSE_TEST_DSN"]) as conn:
            n, nulls = conn.execute(
                "SELECT count(*), count(*) FILTER (WHERE vibration_mm_s IS NULL) "
                "FROM telemetry WHERE machine = %s", (machine,)).fetchone()
            assert (n, nulls) == (6, 6)
            conn.execute("DELETE FROM telemetry WHERE machine = %s", (machine,))
    finally:
        writer.close()


@pytest.mark.skipif("PLANTPULSE_TEST_DSN" not in os.environ, reason="needs TimescaleDB")
def test_a_row_the_database_refuses_does_not_block_the_rest():
    import dataclasses

    import psycopg

    from plantingest.db import TelemetryWriter

    machine = f"itest-{uuid.uuid4().hex[:8]}"
    rows = [parse_message(payload(machine=machine, seq=i), None) for i in range(9)]
    for i in (0, 4):  # past the parser's checks, as an unforeseen bad value would be
        rows[i] = dataclasses.replace(rows[i], sample_counter=2**31)
    writer = TelemetryWriter(os.environ["PLANTPULSE_TEST_DSN"])
    try:
        assert writer.write_valid(rows) == (7, [rows[0], rows[4]])
    finally:
        writer.close()
        with psycopg.connect(os.environ["PLANTPULSE_TEST_DSN"]) as conn:
            conn.execute("DELETE FROM telemetry WHERE machine = %s", (machine,))
