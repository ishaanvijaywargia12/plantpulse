"""Simulator entry point: one Modbus TCP server per machine, a 10 Hz update loop, and a
small HTTP API for manual fault injection.

    GET  /faults          -> active faults
    POST /faults          {"machine": "pump-01", "type": "overheat", "duration_s": 120,
                           "signal": "current_a" (sensor faults only, optional)}
    POST /random_faults   {"mean_interval_s": 300} turns random faults on; 0 turns them off
    GET  /healthz         -> ok

Configuration (environment variables):
    TICK_HZ                 update rate, default 10
    FAULT_MEAN_INTERVAL_S   mean seconds between random faults per machine; 0 disables (default 0)
    FAULT_SEED              RNG seed for reproducible runs, default 42
    GROUND_TRUTH_PATH       default /data/ground_truth.jsonl
    HTTP_PORT               default 8080
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pymodbus.datastore import (
    ModbusSequentialDataBlock,
    ModbusServerContext,
    ModbusSlaveContext,
)
from pymodbus.server import ModbusTcpServer

from .faults import FaultInjector, GroundTruthLog
from .plant import Plant
from .registers import BLOCK_SIZE, encode_block

log = logging.getLogger("plantsim")

FC_HOLDING = 3


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def make_http_handler(injector: FaultInjector):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: object) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 (http.server naming)
            if self.path == "/healthz":
                self._send(200, {"status": "ok"})
            elif self.path == "/faults":
                self._send(200, injector.active())
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path == "/random_faults":
                # {"mean_interval_s": 300} turns random faults on; 0 turns them off.
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    interval = float(json.loads(self.rfile.read(length) or b"{}")["mean_interval_s"])
                except (KeyError, ValueError, json.JSONDecodeError) as exc:
                    self._send(400, {"error": str(exc)})
                    return
                injector.set_mean_interval(interval or None)
                self._send(200, {"mean_interval_s": interval})
                return
            if self.path != "/faults":
                self._send(404, {"error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                req = json.loads(self.rfile.read(length) or b"{}")
                fault = injector.inject(
                    machine=req["machine"],
                    fault_type=req["type"],
                    duration_s=float(req.get("duration_s", 60)),
                    now_ms=now_ms(),
                    signal=req.get("signal"),
                )
            except (KeyError, ValueError, json.JSONDecodeError) as exc:
                self._send(400, {"error": str(exc)})
                return
            self._send(201, {"fault_id": fault.fault_id, "signal": fault.signal,
                             "start_ts_ms": fault.start_ts_ms, "end_ts_ms": fault.end_ts_ms})

        def log_message(self, fmt: str, *args) -> None:
            if self.path != "/healthz":  # health checks every 2 s would drown the log
                log.info("http: " + fmt, *args)

    return Handler


async def run() -> None:
    tick_hz = float(os.environ.get("TICK_HZ", "10"))
    mean_interval = float(os.environ.get("FAULT_MEAN_INTERVAL_S", "0")) or None
    seed = int(os.environ.get("FAULT_SEED", "42"))
    gt_path = Path(os.environ.get("GROUND_TRUTH_PATH", "/data/ground_truth.jsonl"))
    http_port = int(os.environ.get("HTTP_PORT", "8080"))

    plant = Plant(GroundTruthLog.open(gt_path), seed, mean_interval)
    models, injector = plant.models, plant.injector

    # One Modbus server (one "PLC") per machine, each with its own register block.
    # pymodbus contexts add 1 to the protocol address internally; reads and writes both go
    # through the context, so the convention stays consistent.
    contexts: dict[str, ModbusSlaveContext] = {}
    servers = []
    for m in models:
        ctx = ModbusSlaveContext(hr=ModbusSequentialDataBlock(0, [0] * (BLOCK_SIZE + 1)))
        contexts[m.spec.name] = ctx
        server = ModbusTcpServer(ModbusServerContext(ctx, single=True),
                                 address=("0.0.0.0", m.spec.port))
        servers.append(asyncio.create_task(server.serve_forever()))
        log.info("modbus server for %s on :%d", m.spec.name, m.spec.port)

    httpd = ThreadingHTTPServer(("0.0.0.0", http_port), make_http_handler(injector))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    log.info("fault API on :%d, random faults %s, ground truth -> %s", http_port,
             f"every ~{mean_interval:.0f}s/machine" if mean_interval else "off", gt_path)

    dt = 1.0 / tick_hz
    t0 = time.monotonic()
    next_tick = t0
    counter = 0
    while True:
        ts = now_ms()
        t_s = time.monotonic() - t0
        for name, reported in plant.step(ts, t_s, dt).items():
            # One setValues call writes the whole block, so a poll never sees half an update.
            contexts[name].setValues(FC_HOLDING, 0, encode_block(ts, counter, reported))
        counter += 1
        next_tick += dt  # schedule against absolute time so the loop does not drift
        await asyncio.sleep(max(0.0, next_tick - time.monotonic()))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("pymodbus").setLevel(logging.WARNING)
    asyncio.run(run())


if __name__ == "__main__":
    main()
