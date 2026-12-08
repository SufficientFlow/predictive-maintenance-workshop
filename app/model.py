"""The opponent: a real anomaly detector that plays every level through the same engine.

It is trained only on normal temperature runs made by the same noise generator, never on the
level scripts, and it never reads the activity log. It plays each level one second at a time,
so it never sees ahead. Results are computed once at server start (a few seconds) and are the
same every time, because the level data is seeded.
"""

from __future__ import annotations

import logging

import numpy as np
from sklearn.ensemble import IsolationForest

from .engine import FLAG_HOLD, Level, Run, make_noise

log = logging.getLogger("model")

WINDOW = 12        # seconds of history the detector looks at
CONSECUTIVE = 3    # anomalous seconds in a row before it flags
_X = np.arange(WINDOW) - (WINDOW - 1) / 2


def features(temps) -> list[float]:
    """Shape of the last WINDOW seconds, independent of the machine's normal temperature."""
    a = np.asarray(temps[-WINDOW:], dtype=float)
    slope = float((_X * (a - a.mean())).sum() / (_X**2).sum())
    d = np.diff(a)
    return [slope, float(a[-3:].mean() - a[:-3].mean()), float(d.std()), float(a.max() - a.min())]


def train(seed: int = 7) -> IsolationForest:
    rng = np.random.default_rng(seed)
    rows = []
    for _ in range(60):
        series = rng.uniform(48, 58) + make_noise(rng, 300)
        for end in range(WINDOW, len(series) + 1):
            rows.append(features(series[end - WINDOW:end]))
    detector = IsolationForest(n_estimators=100, contamination=0.003, random_state=seed)
    detector.fit(np.asarray(rows))
    return detector


def play(level: Level, detector: IsolationForest) -> dict:
    """Run one level as the model. Level 3 rule: send an engineer when it flags and one is free."""
    run = Run(level)
    streak = {m.slot: 0 for m in run.machines}
    last_flag = {m.slot: -10_000 for m in run.machines}

    while run.playing:
        run.step()
        watch = [
            m for m in run.machines
            if m.status == "running" and m.flagged_at is None and m.flag_cooldown == 0
            and run.t - last_flag[m.slot] >= FLAG_HOLD
        ]
        if watch:
            X = [features([p[1] for p in m.history[-WINDOW:]]) for m in watch]
            for m, pred in zip(watch, detector.predict(X)):
                streak[m.slot] = streak[m.slot] + 1 if pred == -1 else 0
                if streak[m.slot] >= CONSECUTIVE and run.playing:
                    streak[m.slot] = 0
                    last_flag[m.slot] = run.t
                    run.flag(m)
                    if run.engineers:
                        run.send_engineer(m)
        run.drain()

    return {
        "stats": run.stats(),
        # When the model reacted, per machine number in the script (mapped per player later).
        "actions": {m.script_id: m.actions for m in run.machines},
    }


def compute(levels: dict[int, Level]) -> dict[int, dict]:
    detector = train()
    results = {n: play(level, detector) for n, level in levels.items()}
    for n, r in results.items():
        log.info("Model level %s: %s, actions %s", n, r["stats"], r["actions"])
    return results
