"""Turn per-sample decisions into alarm events, the unit an operator (and the scorer) sees.

* Debounce: an alarm is raised only after `k` anomalous samples in a row. One noisy sample
  should not page anyone. It costs (k-1) samples of delay.
* Hold: an open alarm stays open until no anomalous sample has been seen for `clear_s`, so
  a fault that flickers around the threshold is one alarm, not twenty.
* Samples with no decision (missing data, warm-up) neither extend nor break a run.

Times are the sample times (PLC clock), so offline and live results are comparable.
"""

from __future__ import annotations

from dataclasses import dataclass

from .series import SIGNALS, Decisions, Series


@dataclass
class Alarm:
    machine: str
    detector: str
    signal: str        # signal blamed when the alarm was raised
    start_ts: int      # first anomalous sample of the run that raised it
    raise_ts: int      # sample at which the debounce was satisfied (= detection time)
    end_ts: int        # last anomalous sample
    peak_score: float
    closed: bool = False


class EventBuilder:
    """Alarms are per signal: "pump-01 vibration high" and "pump-01 current bad" are separate
    alarms, as on an operator's alarm list, so a new fault on another signal raises its own
    alarm even while an older one is still open."""

    def __init__(self, machine: str, detector: str, k: int = 3, clear_s: float = 30.0) -> None:
        self.machine, self.detector = machine, detector
        self.k, self.clear_ms = k, int(clear_s * 1000)
        self.open: dict[int, Alarm] = {}       # signal index -> open alarm
        self._run: dict[int, int] = {}         # signal index -> anomalous samples in a row
        self._run_start: dict[int, int] = {}

    def update(self, s: Series, d: Decisions) -> tuple[list[Alarm], list[Alarm]]:
        """Returns (alarms raised in this chunk, alarms closed in this chunk)."""
        raised: list[Alarm] = []
        closed: list[Alarm] = []
        for ts, h, j, sc in zip(s.ts_ms.tolist(), d.hit.tolist(), d.signal.tolist(),
                                d.score.tolist()):
            for sj in [sj for sj, a in self.open.items() if ts - a.end_ts > self.clear_ms]:
                a = self.open.pop(sj)
                a.closed = True
                closed.append(a)
            if h < 0:
                continue
            if h == 0:
                # A normal sample breaks every run. Runs are not reset when the blamed signal
                # alternates during a fault, so a flip-flopping argmax still raises.
                self._run.clear()
                continue
            if j not in self._run:
                self._run_start[j] = ts
            self._run[j] = self._run.get(j, 0) + 1
            if j in self.open:
                a = self.open[j]
                a.end_ts = ts
                a.peak_score = max(a.peak_score, sc)
            elif self._run[j] >= self.k:
                a = Alarm(self.machine, self.detector, SIGNALS[j] if j >= 0 else "",
                          self._run_start[j], ts, ts, sc)
                self.open[j] = a
                raised.append(a)
        return raised, closed

    def flush(self) -> list[Alarm]:
        """Close whatever is open (end of an offline dataset)."""
        out = list(self.open.values())
        for a in out:
            a.closed = True
        self.open.clear()
        return out


def run_offline(machine: str, detector: str, s: Series, d: Decisions, k: int = 3,
                clear_s: float = 30.0) -> list[Alarm]:
    b = EventBuilder(machine, detector, k, clear_s)
    raised, _ = b.update(s, d)
    b.flush()
    return raised
