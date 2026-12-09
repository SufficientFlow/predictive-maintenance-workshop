"""One run of one level: the game rules.

Deterministic on purpose. The noise comes from the level's seed, so every player and the model
see exactly the same data. Only their own actions (flags, engineers, turning machines off)
change what happens next.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

FAULT_SECONDS = 45      # a fault breaks the machine this many seconds after its first sign
ENGINEER_SECONDS = 20   # length of an engineer visit
WARMUP = 60             # seconds of normal data shown before the level starts
FLAG_COOLDOWN = 3       # levels 1-2: seconds before a machine can be flagged again
FLAG_HOLD = 30          # level 3: seconds a flag stays on a machine
Y_RANGE = [35, 95]
FAULTS = {"creep", "climb", "wobble", "surge"}
# Everything else is a red herring: spike, bump, warm, settle (warms up a few degrees, then holds)
# and jitter (a noisy sensor that looks like a wobble but never climbs).
JITTER_SECONDS = 40
DEFAULT_REPORTS = {
    "creep": "Replaced a worn bearing on #{m}.",
    "climb": "Fixed the cooling pump on #{m}. It could not keep up at high RPM.",
    "wobble": "Fixed a cracked fan blade on #{m}.",
    "surge": "Replaced a failed cooling pump on #{m}.",
}
LEVELS_DIR = Path(__file__).resolve().parent.parent / "levels"


def make_noise(rng: np.random.Generator, n: int, amp: float = 1.0) -> np.ndarray:
    """Small, bell-shaped noise between -1.5*amp and 1.5*amp."""
    return (rng.random(n) + rng.random(n) + rng.random(n) - 1.5) * amp


def offset_for(kind: str, p: float, amount: float | None = None) -> float:
    """Temperature added by an event after p seconds of progress."""
    s = min(1.0, p / FAULT_SECONDS)
    if kind == "spike":
        return (amount or 16) * math.sin(math.pi * p / 4) if p < 4 else 0.0
    if kind == "bump":
        return (amount or 9) * math.sin(math.pi * p / 30) if p < 30 else 0.0
    if kind == "settle":
        r = min(1.0, p / 12)
        return (amount or 6) * r * r * (3 - 2 * r)
    if kind == "warm":
        return min(3.0, p * 0.15)
    if kind == "creep":
        return 30 * s**1.6
    if kind == "climb":
        return 4 * min(1.0, p / 8) + 28 * s**1.5
    if kind == "wobble":
        return 16 * s**1.4
    if kind == "surge":
        return 32 * s**0.7
    return 0.0


@dataclass
class Level:
    level: int
    title: str
    duration: int
    controls: dict
    machines: list[dict]
    events: list[dict]
    temp_noise: list[np.ndarray]    # per machine slot, indexed by t + WARMUP
    wobble_noise: list[np.ndarray]
    rpm_noise: list[np.ndarray]


def load_level(n: int) -> Level:
    data = json.loads((LEVELS_DIR / f"level{n}.json").read_text())
    rng = np.random.default_rng(data["seed"])
    size = WARMUP + data["duration"] + 1
    count = len(data["machines"])
    return Level(
        level=data["level"],
        title=data["title"],
        duration=data["duration"],
        controls=data["controls"],
        machines=data["machines"],
        events=data["events"],
        temp_noise=[make_noise(rng, size) for _ in range(count)],
        wobble_noise=[make_noise(rng, size) for _ in range(count)],
        rpm_noise=[make_noise(rng, size) for _ in range(count)],
    )


@dataclass
class Machine:
    slot: int
    id: int            # the number this player sees
    script_id: int     # the number in the level script
    base: float
    base_rpm: int
    rpm: int
    temp: float = 0.0
    status: str = "running"    # running | engineer | off | broken
    flagged_at: int | None = None
    flag_cooldown: int = 0
    restarting: int = 0
    was_off: bool = False
    actions: list[int] = field(default_factory=list)
    history: list[list] = field(default_factory=list)

    @property
    def live(self) -> bool:
        return self.status == "running" or (self.status == "engineer" and not self.was_off)


@dataclass
class Event:
    kind: str
    at: int
    machine: Machine | None    # None = affects every machine
    log: list | None = None
    report: str | None = None
    rpm: int = 0
    indoor: int | None = None
    amount: float | None = None
    started: bool = False
    progress: int = 0
    resolved: bool = False
    broken: bool = False
    fixed_at: int = 0
    fix_offset: float = 0.0
    first_react: int | None = None

    @property
    def fault(self) -> bool:
        return self.kind in FAULTS


@dataclass
class Engineer:
    name: str
    machine: Machine | None = None
    left: int = 0


class Run:
    def __init__(self, level: Level, id_map: dict[int, int] | None = None):
        self.L = level
        self.n = level.level
        self.t = 0
        self.finished = False
        self.outbox: list[dict] = []   # messages for the player since the last drain
        self.logs: list[dict] = []     # every log message, resent when a player reconnects

        id_map = id_map or {}
        self.machines: list[Machine] = []
        for slot, spec in enumerate(level.machines):
            m = Machine(
                slot=slot, id=id_map.get(spec["id"], spec["id"]), script_id=spec["id"],
                base=spec["temp"], base_rpm=spec["rpm"], rpm=spec["rpm"],
            )
            for t in range(-WARMUP, 1):
                m.history.append([t, round(m.base + self._noise(m, t), 1)])
            m.temp = m.history[-1][1]
            self.machines.append(m)
        by_script_id = {m.script_id: m for m in self.machines}

        self.events = [
            Event(
                kind=e["kind"], at=e["at"],
                machine=by_script_id[e["machine"]] if e.get("machine") is not None else None,
                log=e.get("log"), report=e.get("report"), rpm=e.get("rpm", 0), indoor=e.get("indoor"),
                amount=e.get("amount"),
            )
            for e in level.events
        ]
        self.engineers = (
            [Engineer("Engineer A"), Engineer("Engineer B")] if level.controls.get("engineers") else []
        )
        self.score = 0
        self.caught = 0
        self.false_alarms = 0
        self.detect: list[int] = []
        self.pending_flags: list[bool] = []
        self.output = 0.0
        self.downtime = 0
        self.indoor = 21
        self.flags = 0
        self.log("system", "Shift started." + (" 2 engineers on duty." if self.engineers else ""))

    # ---- helpers ---------------------------------------------------------------------------

    def _noise(self, m: Machine, t: int, amp: float = 1.0) -> float:
        return float(self.L.temp_noise[m.slot][t + WARMUP]) * amp

    def _fill(self, text: str, m: Machine | None) -> str:
        return text.replace("{m}", str(m.id)) if m else text

    def log(self, kind: str, text: str) -> None:
        if not self.L.controls.get("log"):
            return
        msg = {"type": "log", "t": self.t, "kind": kind, "text": text}
        self.logs.append(msg)
        self.outbox.append(msg)

    def machine(self, display_id) -> Machine | None:
        try:
            display_id = int(display_id)
        except (TypeError, ValueError):
            return None
        return next((m for m in self.machines if m.id == display_id), None)

    def active_fault(self, m: Machine) -> Event | None:
        for e in self.events:
            if e.machine is m and e.fault and e.started and not e.resolved and not e.broken:
                return e
        return None

    def _act(self, m: Machine) -> None:
        """Remember when the player reacted to a machine (for the replay)."""
        if not m.actions or m.actions[-1] != self.t:
            m.actions.append(self.t)

    def _resolve(self, e: Event, m: Machine) -> None:
        e.resolved = True
        e.fixed_at = self.t
        e.fix_offset = offset_for(e.kind, e.progress, e.amount)
        if e.rpm:
            m.rpm = m.base_rpm

    @property
    def playing(self) -> bool:
        return not self.finished and self.t < self.L.duration

    # ---- the clock -------------------------------------------------------------------------

    def step(self) -> None:
        if not self.playing:
            return
        self.t += 1
        t = self.t

        for e in self.events:
            if e.started or e.at > t:
                continue
            e.started = True
            if e.log:
                self.log(e.log[0], self._fill(e.log[1], e.machine))
            if e.rpm and e.machine:
                e.machine.rpm = e.machine.base_rpm + e.rpm
            if e.indoor is not None:
                self.indoor = e.indoor

        for g in self.engineers:
            if g.machine:
                g.left -= 1
                if g.left <= 0:
                    self._finish_visit(g)

        for e in self.events:
            # Faults freeze while their machine is off or being fixed. Red herrings and events
            # for the whole hall just carry on.
            if not e.started or e.resolved or e.broken:
                continue
            if not e.fault or e.machine is None or e.machine.status == "running":
                e.progress += 1

        for m in self.machines:
            offset = 0.0
            wobble = 0.0
            for e in self.events:
                if not e.started or (e.machine is not m and e.machine is not None):
                    continue
                if e.resolved:
                    offset += e.fix_offset * max(0.0, 1 - (t - e.fixed_at) / 8)
                    continue
                offset += offset_for(e.kind, e.progress, e.amount)
                if e.kind == "wobble":
                    wobble += 6 * min(1.0, e.progress / FAULT_SECONDS)
                elif e.kind == "jitter" and e.progress < JITTER_SECONDS:
                    wobble += (e.amount or 3) * min(1.0, e.progress / 6)

            if m.live:
                target = m.base + offset + self._noise(m, t) + wobble * float(self.L.wobble_noise[m.slot][t + WARMUP])
                if m.restarting > 0:
                    m.temp += (target - m.temp) * 0.35
                    m.restarting -= 1
                else:
                    m.temp = target
                self.output += m.rpm / 1000
            else:
                ambient = 24 if m.status == "broken" else 32
                m.temp += (ambient - m.temp) * 0.06 + self._noise(m, t, 0.2)
                self.downtime += 1
                if m.status == "off":
                    self.score -= 1

            f = self.active_fault(m)
            if f and f.progress >= FAULT_SECONDS:
                f.broken = True
                m.status = "broken"
                self.score -= 150 if self.n == 3 else 100
                self.log("system", f"Machine #{m.id} broke down.")

            if m.flag_cooldown > 0:
                m.flag_cooldown -= 1
            if m.flagged_at is not None and t - m.flagged_at >= FLAG_HOLD:
                m.flagged_at = None
            m.history.append([t, round(m.temp, 1)])

        self.outbox.append(self.tick_msg())
        if t >= self.L.duration:
            self._finish()

    # ---- player actions --------------------------------------------------------------------

    def flag(self, m: Machine) -> None:
        if not self.playing or m.status == "broken" or m.flag_cooldown > 0 or m.flagged_at is not None:
            return
        self.flags += 1
        self._act(m)
        self.log("you", f"You flagged machine #{m.id}.")
        f = self.active_fault(m)

        if self.n == 3:
            # Level 3: no feedback until the level ends, so flags can't be used to test machines.
            m.flagged_at = self.t
            self.pending_flags.append(f is not None)
            if f and f.first_react is None:
                f.first_react = self.t
            self.outbox.append(self.tick_msg())
            return

        m.flag_cooldown = FLAG_COOLDOWN
        if f:
            self.score += 100 + max(0, 45 - (self.t - f.at))
            self.caught += 1
            self.detect.append(self.t - f.at)
            self._resolve(f, m)
            self.log("system", f"Maintenance fixed machine #{m.id}.")
        else:
            self.score -= 40
            self.false_alarms += 1
        self.outbox.append({"type": "flag_result", "machine": m.id, "correct": f is not None, "t": self.t})
        self.outbox.append(self.tick_msg())

    def send_engineer(self, m: Machine) -> None:
        g = next((x for x in self.engineers if x.machine is None), None)
        if not self.playing or g is None or m.status not in ("running", "off"):
            return
        g.machine = m
        g.left = ENGINEER_SECONDS
        m.was_off = m.status == "off"
        m.status = "engineer"
        self._act(m)
        f = self.active_fault(m)
        if f and f.first_react is None:
            f.first_react = self.t
        self.log("engineer", f"Heading to machine #{m.id}.")
        self.outbox.append(self.tick_msg())

    def turn_off(self, m: Machine) -> None:
        if not self.playing or not self.engineers or m.status != "running":
            return
        m.status = "off"
        self._act(m)
        self.log("you", f"You turned off machine #{m.id}.")
        self.outbox.append(self.tick_msg())

    def _finish_visit(self, g: Engineer) -> None:
        m = g.machine
        g.machine = None
        f = self.active_fault(m)
        if f:
            react = f.first_react if f.first_react is not None else self.t
            self.score += 100 + max(0, 45 - (react - f.at))
            self.caught += 1
            self.detect.append(react - f.at)
            self._resolve(f, m)
            self.log("engineer", self._fill(f.report or DEFAULT_REPORTS[f.kind], m))
        else:
            self.score -= 40
            self.false_alarms += 1
            self.log("engineer", f"Checked machine #{m.id}. Nothing found.")
        if m.was_off:
            m.restarting = 6
        m.was_off = False
        m.status = "running"

    def _finish(self) -> None:
        self.finished = True
        if self.n == 3:
            for ok in self.pending_flags:
                if not ok:
                    self.score -= 40
                    self.false_alarms += 1
        else:
            for e in self.events:
                if e.fault and e.started and not e.resolved and not e.broken:
                    self.score -= 100

    # ---- messages --------------------------------------------------------------------------

    def drain(self) -> list[dict]:
        out, self.outbox = self.outbox, []
        return out

    def level_start_msg(self) -> dict:
        return {
            "type": "level_start", "level": self.n, "title": self.L.title, "duration": self.L.duration,
            "yRange": Y_RANGE, "controls": self.L.controls, "machines": [m.id for m in self.machines],
            "history": {m.id: m.history for m in self.machines},
        }

    def tick_msg(self) -> dict:
        free = sum(1 for g in self.engineers if g.machine is None)
        online = sum(1 for m in self.machines if m.live)
        stats = [{"label": "Machines online", "value": f"{online} / {len(self.machines)}"}]
        if self.n == 3:
            stats.append({"label": "Output this shift", "value": f"{round(self.output):,} units"})
            stats.append({"label": "Downtime", "value": f"{self.downtime // 60:02d}:{self.downtime % 60:02d}"})
        if self.n >= 2:
            stats.append({"label": "Indoor temperature", "value": f"{self.indoor} °C"})
        stats.append({"label": "Your flags", "value": str(self.flags)})
        playing = self.playing
        return {
            "type": "tick", "t": self.t, "score": self.score, "stats": stats,
            "engineers": [
                {"name": g.name, "machine": g.machine.id if g.machine else None,
                 "secondsLeft": g.left, "total": ENGINEER_SECONDS}
                for g in self.engineers
            ],
            "machines": {
                m.id: {
                    "temp": round(m.temp, 1),
                    "rpm": m.rpm + round(float(self.L.rpm_noise[m.slot][self.t + WARMUP]) * 15) if m.live else 0,
                    "status": m.status,
                    "flaggedAt": m.flagged_at,
                    "canFlag": playing and m.status != "broken" and m.flag_cooldown == 0 and m.flagged_at is None,
                    "canSend": playing and free > 0 and m.status in ("running", "off"),
                    "canTurnOff": playing and bool(self.engineers) and m.status == "running",
                }
                for m in self.machines
            },
        }

    def stats(self) -> dict:
        """Result numbers for the results screen and the database."""
        return {
            "caught": self.caught,
            "faults": sum(1 for e in self.events if e.fault and e.started),
            "falseAlarms": self.false_alarms,
            "avgDetect": round(sum(self.detect) / len(self.detect)) if self.detect else None,
            "score": self.score,
        }

    def event_machines(self) -> list[Machine]:
        """Machines that had their own event: these get a replay."""
        return [m for m in self.machines if any(e.machine is m and e.started for e in self.events)]
