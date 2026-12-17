"""Fit everything that needs fitting, from healthy data only.

The training data is 24 simulated hours with no faults (seed 11): the "commissioning
baseline" a real plant would record after installation. No fault labels are used anywhere
in training; labels are used only to choose thresholds (validation) and to score (test).

    python -m plantdetect.train --out models/models.joblib
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

import joblib

from .iforest import IForestModel
from .rules import calibrate_flatline
from .series import Series

TRAIN_HOURS = 24
TRAIN_SEED = 11


@dataclass
class Models:
    flatline_len: dict[str, list[int]]
    iforest: dict[str, IForestModel]
    baseline: dict[str, tuple[list[float], list[float]]]  # per signal: means, variances


def by_machine(samples) -> dict[str, Series]:
    rows: dict[str, list] = {}
    for ts, machine, values in samples:
        rows.setdefault(machine, []).append((ts, values))
    return {m: Series.from_rows(r) for m, r in rows.items()}


def train(healthy: dict[str, Series]) -> Models:
    return Models(
        flatline_len={m: calibrate_flatline(s) for m, s in healthy.items()},
        iforest={m: IForestModel.train(s) for m, s in healthy.items()},
        baseline={m: (s.X.mean(axis=0).tolist(), s.X.var(axis=0).tolist())
                  for m, s in healthy.items()},
    )


def generate_training_data() -> dict[str, Series]:
    from plantsim.offline import generate  # only needed when training

    return by_machine(generate(TRAIN_HOURS, TRAIN_SEED, None).samples)


def main() -> None:
    ap = argparse.ArgumentParser(description="train detectors on healthy simulated data")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    # Run as `python -m plantdetect.train`, this file is the module __main__, and a Models
    # built here would be pickled as "__main__.Models", loadable only by another __main__
    # that happens to define Models. Build it with the importable module's class instead.
    from plantdetect import train as importable

    models = importable.train(importable.generate_training_data())
    a.out.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(models, a.out)
    for m, lens in models.flatline_len.items():
        print(f"{m}: flatline run lengths {lens}, "
              f"iforest train max score {models.iforest[m].train_score_max:.4f}")


if __name__ == "__main__":
    main()
