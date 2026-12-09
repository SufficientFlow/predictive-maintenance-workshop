"""The opponent: a real anomaly detector that plays every level through the same engine.

It is trained only on normal temperature data made by the same noise generator, never on the
level scripts, and it never reads the activity log. It plays each level one second at a time,
so it never sees ahead. Results are computed once at server start (a few seconds) and are the
same every time, because the level data is seeded.

What makes it reasonably good:
- It compares each machine with its own normal level (a baseline from earlier data), so it
  notices a rise of a few degrees long before a person would.
- It smooths with a rolling median, so a short spike doesn't fool it.
- It reads the indoor temperature sensor and expects machines to warm up with the hall, so a
  warmer room doesn't fool it either.
- After it acts on a machine, it learns that machine's new normal instead of flagging it again.

What it can't do: read the log. A test, a planned RPM change or a faulty sensor looks exactly
like a fault to it.
"""

from __future__ import annotations

import logging

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from sklearn.covariance import EllipticEnvelope

from .engine import Level, Run, make_noise

log = logging.getLogger("model")

SMOOTH = 9          # rolling median width: ignores anything shorter than ~4 seconds
SLOPE_SPAN = 20     # seconds used for the trend
VOL_SPAN = 15       # seconds used for how jumpy the line is
BASE_FROM = 80      # the baseline is the median of t-80 .. t-10 ...
BASE_TO = 10
MIN_BASE = 8        # ... and needs at least this many seconds of data
SETTLE = 6          # seconds to ignore a machine after acting on it
CONSECUTIVE = 4     # anomalous seconds in a row before it acts
ROOM_LAG = 0.12     # machines follow the indoor temperature with a delay (per-second catch-up)
NORMAL_INDOOR = 21
NEED = SLOPE_SPAN + SMOOTH - 1
_X = np.arange(SLOPE_SPAN) - (SLOPE_SPAN - 1) / 2


def raw_features(temps: np.ndarray, base: float) -> tuple[float, float, float]:
    """Level above baseline, trend and jumpiness of one machine's recent temperatures."""
    a = np.asarray(temps[-NEED:], dtype=float)
    med = np.median(sliding_window_view(a, SMOOTH), axis=1)
    level = float(med[-1] - base)
    slope = float((_X * (med - med.mean())).sum() / (_X**2).sum())
    vol = float(np.median(np.abs(np.diff(a[-(VOL_SPAN + 1):]))))
    return level, slope, vol


def _baseline(times: np.ndarray, temps: np.ndarray, t: int, since: int) -> float | None:
    mask = (times >= max(since, t - BASE_FROM)) & (times <= t - BASE_TO)
    return float(np.median(temps[mask])) if mask.sum() >= MIN_BASE else None


class Detector:
    def __init__(self, seed: int = 7):
        rng = np.random.default_rng(seed)
        rows = []
        n = 300
        times = np.arange(n)
        for _ in range(100):
            temps = rng.uniform(48, 58) + make_noise(rng, n)
            for t in range(BASE_FROM, n):
                rows.append(raw_features(temps[: t + 1], _baseline(times, temps, t, 0)))
        X = np.asarray(rows)
        # Learns the normal average and spread of the three numbers, then scores every second by
        # its distance from normal (Mahalanobis distance). Far outside = anomaly.
        self.envelope = EllipticEnvelope(random_state=seed).fit(X)
        self.threshold = float(np.quantile(self.envelope.score_samples(X), 0.001))
        self.vol_limit = float(np.quantile(X[:, 2], 0.999))

    def anomalous(self, feats: list) -> list[bool]:
        scores = self.envelope.score_samples(np.asarray(feats))
        out = []
        for (level, slope, vol), score in zip(feats, scores):
            # Faults heat up or start shaking. Cooling down after a repair is not a fault.
            looks_like_fault = (level > 0 and slope > 0) or vol > self.vol_limit
            out.append(bool(score < self.threshold and looks_like_fault))
        return out


def play(level: Level, detector: Detector) -> dict:
    """Run one level as the model.

    Levels 1-2: it flags. Level 3: it sends a free engineer straight away (a flag there only
    risks -40, the engineer already counts as its reaction). If both are busy it turns the
    machine off and sends the first engineer who comes back.
    """
    run = Run(level)
    streak = {m.slot: 0 for m in run.machines}
    since = {m.slot: -10_000 for m in run.machines}
    queue = []
    room = 0.0                                   # how much warmer the hall makes the machines
    seen = {m.slot: [(p[0], p[1]) for p in m.history] for m in run.machines}

    while run.playing:
        run.step()
        t = run.t
        if not run.playing:
            break

        room += (run.indoor - NORMAL_INDOOR - room) * ROOM_LAG
        for m in run.machines:
            seen[m.slot].append((t, m.temp - room))
            if not m.live:
                since[m.slot] = t + SETTLE   # rebuild its baseline once it runs again

        # Engineers who came back go to machines it turned off.
        while queue and any(g.machine is None for g in run.engineers):
            run.send_engineer(queue.pop(0))

        feats, ready = [], []
        for m in run.machines:
            if m.status != "running" or t < since[m.slot]:
                streak[m.slot] = 0
                continue
            times = np.array([p[0] for p in seen[m.slot]])
            temps = np.array([p[1] for p in seen[m.slot]])
            base = _baseline(times, temps, t, since[m.slot])
            if base is None:
                streak[m.slot] = 0
                continue
            feats.append(raw_features(temps, base))
            ready.append(m)

        if ready:
            for m, bad in zip(ready, detector.anomalous(feats)):
                can_act = m.flagged_at is None and m.flag_cooldown == 0
                streak[m.slot] = streak[m.slot] + 1 if bad and can_act else 0
                if streak[m.slot] < CONSECUTIVE:
                    continue
                streak[m.slot] = 0
                since[m.slot] = t + SETTLE
                if not run.engineers:
                    run.flag(m)
                elif any(g.machine is None for g in run.engineers):
                    run.send_engineer(m)
                else:
                    run.turn_off(m)
                    queue.append(m)
        run.drain()

    return {
        "stats": run.stats(),
        # When the model reacted, per machine number in the script (mapped per player later).
        "actions": {m.script_id: m.actions for m in run.machines},
    }


def compute(levels: dict[int, Level]) -> dict[int, dict]:
    detector = Detector()
    results = {n: play(level, detector) for n, level in levels.items()}
    for n, r in results.items():
        log.info("Model level %s: %s, actions %s", n, r["stats"], r["actions"])
    return results
