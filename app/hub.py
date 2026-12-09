"""Connected players, the host's controls and the one-second clock.

Flow: the host opens a level from /admin. Every connected player who isn't mid-level and hasn't
played it yet starts straight away. Players who join later, or finish the previous level later,
start it on their own (a "Start level N" button on the results screen). Each player plays each
level once per workshop round. After level 3 players get a short feedback poll.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
from dataclasses import dataclass, field

from fastapi import WebSocket

from .db import DB
from .engine import Level, Run, Y_RANGE

log = logging.getLogger("hub")


def clean_text(raw, limit: int) -> str:
    text = "".join(ch for ch in str(raw or "") if ch.isprintable() or ch == "\n")
    return text.strip()[:limit]


def clean_rating(raw) -> int | None:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and 1 <= raw <= 5 else None


def clean_nickname(raw) -> str:
    name = re.sub(r"\s+", " ", str(raw or "")).strip()
    name = "".join(ch for ch in name if ch.isprintable())
    return name[:20] or "Player"


@dataclass
class Player:
    id: str
    nickname: str
    ws: WebSocket | None = None
    run: Run | None = None
    last_end: dict | None = None    # resent if the player refreshes on the results screen
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class Hub:
    def __init__(self, db: DB, levels: dict[int, Level], model: dict[int, dict]):
        self.db = db
        self.levels = levels
        self.model = model
        self.round = int(db.get("round", "1"))
        self.open_level = int(db.get("open_level", "0"))
        self.players: dict[str, Player] = {}
        self._tasks: set[asyncio.Task] = set()

    # ---- sending ---------------------------------------------------------------------------

    async def send(self, p: Player, *msgs: dict) -> None:
        ws = p.ws
        if not ws:
            return
        try:
            async with p.lock:
                for msg in msgs:
                    await asyncio.wait_for(ws.send_json(msg), timeout=5)
        except Exception:
            if p.ws is ws:
                p.ws = None

    # ---- player flow -----------------------------------------------------------------------

    def can_start(self, p: Player) -> bool:
        if not self.open_level or (p.run and p.run.playing):
            return False
        return self.open_level not in self.db.scores(self.round, p.id)

    def waiting_msg(self, p: Player) -> dict:
        nxt = self.open_level + 1
        if nxt > 3:
            return {"type": "waiting", "level": 3, "title": self.levels[3].title, "done": True,
                    "feedback": self.feedback(p)}
        return {"type": "waiting", "level": nxt, "title": self.levels[nxt].title, "done": False}

    async def join(self, ws: WebSocket, msg: dict) -> Player | None:
        pid = str(msg.get("playerId") or "")[:64]
        if not pid:
            return None
        nickname = clean_nickname(msg.get("nickname"))
        p = self.players.get(pid)
        if p is None:
            p = self.players[pid] = Player(pid, nickname)
        old = p.ws
        p.ws = ws
        p.nickname = nickname
        self.db.upsert_player(pid, nickname)
        if old and old is not ws:
            try:
                await old.close()   # the same player opened a second tab
            except Exception:
                pass

        if p.run and p.run.playing:
            await self.send(p, p.run.level_start_msg(), *p.run.logs, p.run.tick_msg())
        elif p.last_end:
            await self.send(p, self.end_msg(p))   # results, with a Start button if the next level is open
        elif self.can_start(p):
            await self.start_run(p)
        else:
            await self.send(p, self.waiting_msg(p))
        return p

    async def start_run(self, p: Player) -> None:
        n = self.open_level
        # Machine numbers are shuffled per player, so copying a neighbour doesn't work.
        ids = [m["id"] for m in self.levels[n].machines]
        shuffled = ids[:] if len(ids) == 1 else random.Random(f"{p.id}:{n}").sample(ids, len(ids))
        p.run = Run(self.levels[n], dict(zip(ids, shuffled)))
        p.last_end = None
        p.run.drain()
        await self.send(p, p.run.level_start_msg(), *p.run.logs, p.run.tick_msg())

    async def handle(self, p: Player, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "start":
            if self.can_start(p):
                await self.start_run(p)
            return
        if kind == "feedback":
            await self.save_feedback(p, msg)
            return
        run = p.run
        if not run or not run.playing:
            return
        m = run.machine(msg.get("machine"))
        if not m:
            return
        if kind == "flag":
            run.flag(m)
        elif kind == "send_engineer":
            run.send_engineer(m)
        elif kind == "turn_off":
            run.turn_off(m)
        await self.send(p, *run.drain())

    def finish(self, p: Player) -> dict:
        run = p.run
        n = run.n
        you = run.stats()
        self.db.save_result(self.round, p.id, n, you)
        model = self.model[n]
        totals = None
        if n == 3:
            mine = self.db.scores(self.round, p.id)
            totals = [
                {"level": k, "you": mine.get(k), "model": self.model[k]["stats"]["score"]} for k in (1, 2, 3)
            ]
        p.last_end = {
            "type": "level_end", "level": n, "nextLevel": n + 1 if n < 3 else None,
            "duration": run.L.duration, "yRange": Y_RANGE,
            "you": you, "model": model["stats"], "totals": totals,
            "replays": [
                {
                    "machine": m.id,
                    "temps": [pt for pt in m.history if pt[0] >= 0],
                    "youAt": m.actions,
                    "modelAt": model["actions"].get(m.script_id, []),
                }
                for m in run.event_machines()
            ],
        }
        return self.end_msg(p)

    def end_msg(self, p: Player) -> dict:
        """Results, plus which level the player may start now (if any)."""
        msg = {**p.last_end, "startLevel": self.open_level if self.can_start(p) else None}
        if msg["level"] == 3:
            msg["feedback"] = self.feedback(p)
        return msg

    # ---- feedback poll ---------------------------------------------------------------------

    def feedback(self, p: Player) -> dict:
        """The player's earlier answer, so a refresh shows "thanks" instead of an empty form."""
        return {"answer": self.db.get_feedback(self.round, p.id)}

    async def save_feedback(self, p: Player, msg: dict) -> None:
        presentation, game = clean_rating(msg.get("presentation")), clean_rating(msg.get("game"))
        comment = clean_text(msg.get("comment"), 1000)
        if presentation is None and game is None and not comment:
            return
        self.db.save_feedback(self.round, p.id, presentation, game, comment)
        await self.send(p, {"type": "feedback_saved", **self.feedback(p)})

    # ---- the clock -------------------------------------------------------------------------

    async def tick_loop(self) -> None:
        loop = asyncio.get_running_loop()
        next_at = loop.time()
        while True:
            next_at += 1
            await asyncio.sleep(max(0.0, next_at - loop.time()))
            try:
                for p in list(self.players.values()):
                    if not (p.run and p.run.playing):
                        continue
                    p.run.step()
                    msgs = p.run.drain()
                    if p.run.finished:
                        msgs.append(self.finish(p))
                    if p.ws:
                        # Not awaited: one slow laptop must not hold up everyone's clock.
                        task = asyncio.create_task(self.send(p, *msgs))
                        self._tasks.add(task)
                        task.add_done_callback(self._tasks.discard)
            except Exception:
                log.exception("tick failed")

    # ---- host controls ---------------------------------------------------------------------

    async def open(self, n: int) -> None:
        self.open_level = n
        self.db.set("open_level", n)
        log.info("Host opened level %s", n)
        for p in list(self.players.values()):
            if not (p.ws and self.can_start(p)):
                continue
            if p.last_end:
                # On the results screen: show the next level's guide and a Start button, so
                # nobody gets pulled into a level before they've read what's new.
                await self.send(p, self.end_msg(p))
            else:
                await self.start_run(p)

    async def new_round(self) -> None:
        self.round += 1
        self.open_level = 0
        self.db.set("round", self.round)
        self.db.set("open_level", 0)
        log.info("New workshop round %s", self.round)
        for p in list(self.players.values()):
            p.run = None
            p.last_end = None
            await self.send(p, {"type": "reset"})
        self.players = {pid: p for pid, p in self.players.items() if p.ws}

    def status(self) -> dict:
        return {
            "round": self.round,
            "openLevel": self.open_level,
            "connected": sum(1 for p in self.players.values() if p.ws),
            "playing": sum(1 for p in self.players.values() if p.run and p.run.playing),
            "titles": {n: lv.title for n, lv in self.levels.items()},
        }

    def leaderboards(self, round_: int) -> dict:
        boards: dict[str, list] = {"1": [], "2": [], "3": [], "total": []}
        totals: dict[str, dict] = {}
        for r in self.db.results(round_):
            entry = {"playerId": r["player_id"], "nickname": r["nickname"], "hidden": bool(r["hidden"])}
            boards[str(r["level"])].append({**entry, "points": r["score"]})
            t = totals.setdefault(r["player_id"], {**entry, "points": 0, "levels": 0})
            t["points"] += r["score"]
            t["levels"] += 1
        boards["total"] = list(totals.values())
        # The model's total only counts levels that have been played, so it stays a fair comparison mid-workshop.
        reached = {r["level"] for r in self.db.results(round_)}
        if round_ == self.round:
            reached |= set(range(1, self.open_level + 1))
        model_total = 0
        for n in (1, 2, 3):
            score = self.model[n]["stats"]["score"]
            if n in reached:
                model_total += score
            boards[str(n)].append({"nickname": "THE MODEL", "points": score, "isModel": True})
        boards["total"].append(
            {"nickname": "THE MODEL", "points": model_total, "isModel": True, "levels": len(reached)}
        )
        for rows in boards.values():
            rows.sort(key=lambda r: r["points"], reverse=True)
        return boards
