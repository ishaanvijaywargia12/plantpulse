"""Ingest service: MQTT (collector telemetry) -> TimescaleDB.

Delivery is at-least-once end to end, with no loss when this service or the database
restarts:

* The MQTT session is persistent (MQTT v5, clean_start=False, 7-day session expiry), so
  the broker queues messages while this service is down.
* Messages are acknowledged manually (PUBACK) only after their rows are committed. If we
  crash before committing, the broker redelivers them.
* Inserts use ON CONFLICT DO NOTHING on (machine, boot_id, seq, time), so redelivered
  messages are dropped as duplicates.
* Backpressure: MQTT v5 Receive Maximum caps unacknowledged messages. While the database
  is down nothing is acked, so the broker stops sending at that cap, holds the rest, and
  this process's memory stays bounded.

Threads: paho's network thread receives messages into the Batcher; the main thread
flushes batches to the database and sends the acks.

Configuration (environment): MQTT_HOST, MQTT_PORT, MQTT_TOPIC, MQTT_CLIENT_ID,
RECEIVE_MAXIMUM, DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD, BATCH_MAX_ROWS,
BATCH_MAX_WAIT_MS, METRICS_PORT, LOG_LEVEL.
"""

from __future__ import annotations

import logging
import os
import signal
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import paho.mqtt.client as mqtt
import psycopg
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties
from prometheus_client import Counter, Gauge, Histogram, start_http_server

from .batcher import Batcher
from .db import TelemetryWriter
from .model import parse_message

log = logging.getLogger("plantingest")

RECEIVED = Counter("plantingest_messages_received_total", "MQTT messages received")
INVALID = Counter("plantingest_messages_invalid_total", "Messages dropped: unparseable or refused")
INSERTED = Counter("plantingest_rows_inserted_total", "Rows written to TimescaleDB")
DUPLICATES = Counter("plantingest_rows_duplicate_total", "Rows skipped as already stored")
DB_ERRORS = Counter("plantingest_db_errors_total", "Failed batch writes (retried)")
DB_UP = Gauge("plantingest_db_up", "1 if the last database write succeeded")
MQTT_CONNECTED = Gauge("plantingest_mqtt_connected", "1 while connected to the broker")
PENDING = Gauge("plantingest_pending_rows", "Rows received but not yet written")
BATCH_ROWS = Histogram("plantingest_batch_rows", "Rows per database write",
                       buckets=(1, 10, 50, 100, 250, 500, 1000, 2000, 5000))
FLUSH_SECONDS = Histogram("plantingest_flush_seconds", "Database write duration",
                          buckets=(0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 1))
SAMPLE_TO_DB = Histogram(
    "plantingest_sample_to_db_seconds", "PLC sample time -> row committed",
    buckets=(0.025, 0.05, 0.1, 0.15, 0.2, 0.3, 0.5, 1, 2.5, 5, 10, 30, 60))


@dataclass(frozen=True)
class Settings:
    mqtt_host: str = "mosquitto"
    mqtt_port: int = 1883
    topic: str = "plantpulse/+/+/telemetry"
    client_id: str = "plantpulse-ingest"
    receive_maximum: int = 10_000
    dsn: str = ""
    batch_max_rows: int = 2000
    batch_max_wait_s: float = 0.2
    metrics_port: int = 9465

    @classmethod
    def from_env(cls) -> "Settings":
        e = os.environ.get
        dsn = (f"host={e('DB_HOST', 'timescaledb')} port={e('DB_PORT', '5432')} "
               f"dbname={e('DB_NAME', 'plantpulse')} user={e('DB_USER', 'ingest')} "
               f"password={e('DB_PASSWORD', '')}")
        return cls(
            mqtt_host=e("MQTT_HOST", cls.mqtt_host),
            mqtt_port=int(e("MQTT_PORT", cls.mqtt_port)),
            topic=e("MQTT_TOPIC", cls.topic),
            client_id=e("MQTT_CLIENT_ID", cls.client_id),
            receive_maximum=int(e("RECEIVE_MAXIMUM", cls.receive_maximum)),
            dsn=dsn,
            batch_max_rows=int(e("BATCH_MAX_ROWS", cls.batch_max_rows)),
            batch_max_wait_s=int(e("BATCH_MAX_WAIT_MS", "20")) / 1000,
            metrics_port=int(e("METRICS_PORT", cls.metrics_port)),
        )


class IngestService:
    def __init__(self, settings: Settings) -> None:
        if settings.batch_max_rows > settings.receive_maximum:
            # A batch must be able to fill before the broker stops sending, or every flush
            # would wait for the timeout.
            raise ValueError("BATCH_MAX_ROWS must not exceed RECEIVE_MAXIMUM")
        self.s = settings
        self.batcher = Batcher(settings.batch_max_rows, settings.batch_max_wait_s)
        self.writer = TelemetryWriter(settings.dsn)
        self.stop = threading.Event()
        self._generation = 0  # bumped on every (re)connect; see Batcher docstring
        self._retry_at = 0.0
        self._db_backoff = 0.5

        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=settings.client_id,
                                  protocol=mqtt.MQTTv5, manual_ack=True)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.client.reconnect_delay_set(min_delay=1, max_delay=5)

    # ---- MQTT callbacks (network thread) -----------------------------------------------

    def _on_connect(self, client, _userdata, flags, reason_code, _properties) -> None:
        if reason_code.is_failure:
            log.warning("mqtt connect refused: %s", reason_code)
            return
        self._generation += 1
        MQTT_CONNECTED.set(1)
        log.info("mqtt connected (session present: %s), subscribing to %s",
                 flags.session_present, self.s.topic)
        client.subscribe(self.s.topic, qos=1)

    def _on_disconnect(self, _client, _userdata, _flags, reason_code, _properties) -> None:
        MQTT_CONNECTED.set(0)
        log.warning("mqtt disconnected: %s", reason_code)

    def _on_message(self, _client, _userdata, msg: mqtt.MQTTMessage) -> None:
        RECEIVED.inc()
        try:
            row = parse_message(msg.payload, msg.topic)
        except Exception as exc:
            # A bad payload will never become valid: ack it (after the next flush) and
            # count it, rather than have the broker redeliver it forever. Not only
            # InvalidMessage: deeply nested JSON raises RecursionError, and an exception
            # that escapes from here ends paho's network thread for good.
            INVALID.inc()
            log.warning("invalid message on %s: %s", msg.topic, exc)
            row = None
        self.batcher.add(row, (self._generation, msg.mid, msg.qos), time.monotonic())

    # ---- flushing (main thread) --------------------------------------------------------

    def flush(self, now: float) -> None:
        if now < self._retry_at:
            return
        batch = self.batcher.take()
        if not batch.acks:
            return
        started = time.perf_counter()
        try:
            inserted, refused = self.writer.write_valid(batch.rows)
        except psycopg.Error as exc:
            DB_ERRORS.inc()
            DB_UP.set(0)
            self.batcher.put_back(batch, now)
            self._retry_at = now + self._db_backoff
            log.warning("db write of %d rows failed (retry in %.1fs): %s",
                        len(batch.rows), self._db_backoff, str(exc).strip())
            self._db_backoff = min(self._db_backoff * 2, 10.0)
            return
        committed = datetime.now(timezone.utc)
        FLUSH_SECONDS.observe(time.perf_counter() - started)
        DB_UP.set(1)
        self._db_backoff = 0.5
        if batch.rows:
            BATCH_ROWS.observe(len(batch.rows))
        INSERTED.inc(inserted)
        DUPLICATES.inc(len(batch.rows) - len(refused) - inserted)
        INVALID.inc(len(refused))
        for row in refused:
            log.error("row refused by the database, dropped: %s", row)
        for row in batch.rows:
            SAMPLE_TO_DB.observe((committed - row.time).total_seconds())

        # Committed: now it is safe to acknowledge. Acks for an earlier connection are
        # skipped: the broker already redelivered those messages on the new one.
        current = self._generation
        for generation, mid, qos in batch.acks:
            if generation == current and qos > 0:
                self.client.ack(mid, qos)

    def run(self) -> None:
        start_http_server(self.s.metrics_port)
        props = Properties(PacketTypes.CONNECT)
        props.SessionExpiryInterval = 7 * 24 * 3600  # keep our queue for a week offline
        props.ReceiveMaximum = self.s.receive_maximum
        self.client.connect_async(self.s.mqtt_host, self.s.mqtt_port, keepalive=30,
                                  clean_start=False, properties=props)
        self.client.loop_start()
        log.info("ingest started: batch <= %d rows or %.0f ms, receive maximum %d",
                 self.s.batch_max_rows, self.s.batch_max_wait_s * 1000, self.s.receive_maximum)
        try:
            while not self.stop.is_set():
                now = time.monotonic()
                if self.batcher.due(now):
                    self.flush(now)
                PENDING.set(len(self.batcher))
                self.stop.wait(0.01)
            # Shutdown: one last attempt to commit (and ack) what we hold. Anything not
            # acked is redelivered by the broker to the next run.
            self.flush(time.monotonic() + 3600)
        finally:
            self.client.disconnect()
            self.client.loop_stop()
            self.writer.close()
            log.info("ingest stopped")


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    service = IngestService(Settings.from_env())
    signal.signal(signal.SIGTERM, lambda *_: service.stop.set())
    signal.signal(signal.SIGINT, lambda *_: service.stop.set())
    service.run()


if __name__ == "__main__":
    main()
