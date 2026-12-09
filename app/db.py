"""SQLite storage: players, results, feedback and a few settings. One file, standard library only."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

SCHEMA = """
create table if not exists players (
    id          text primary key,
    nickname    text not null,
    hidden      integer not null default 0,
    created_at  real not null
);
create table if not exists results (
    round         integer not null,
    player_id     text not null references players(id),
    level         integer not null,
    score         integer not null,
    caught        integer,
    faults        integer,
    false_alarms  integer,
    avg_detect    integer,
    finished_at   real not null,
    primary key (round, player_id, level)
);
create table if not exists feedback (
    round         integer not null,
    player_id     text not null,
    presentation  integer,
    game          integer,
    comment       text not null default '',
    updated_at    real not null,
    primary key (round, player_id)
);
create table if not exists settings (
    key    text primary key,
    value  text not null
);
"""


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        # The server runs one worker on one event loop, so a single connection is enough.
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("pragma journal_mode=wal")
        self.conn.executescript(SCHEMA)

    def get(self, key: str, default: str) -> str:
        row = self.conn.execute("select value from settings where key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set(self, key: str, value) -> None:
        self.conn.execute(
            "insert into settings (key, value) values (?, ?) "
            "on conflict(key) do update set value = excluded.value",
            (key, str(value)),
        )

    def upsert_player(self, player_id: str, nickname: str) -> None:
        self.conn.execute(
            "insert into players (id, nickname, created_at) values (?, ?, ?) "
            "on conflict(id) do update set nickname = excluded.nickname",
            (player_id, nickname, time.time()),
        )

    def set_hidden(self, player_id: str, hidden: bool) -> None:
        self.conn.execute("update players set hidden = ? where id = ?", (int(hidden), player_id))

    def save_result(self, round_: int, player_id: str, level: int, stats: dict) -> None:
        # "or ignore": only a player's first attempt at a level counts.
        self.conn.execute(
            "insert or ignore into results "
            "(round, player_id, level, score, caught, faults, false_alarms, avg_detect, finished_at) "
            "values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (round_, player_id, level, stats["score"], stats["caught"], stats["faults"],
             stats["falseAlarms"], stats["avgDetect"], time.time()),
        )

    def scores(self, round_: int, player_id: str) -> dict[int, int]:
        rows = self.conn.execute(
            "select level, score from results where round = ? and player_id = ?", (round_, player_id)
        )
        return {r["level"]: r["score"] for r in rows}

    def results(self, round_: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            "select r.player_id, p.nickname, p.hidden, r.level, r.score "
            "from results r join players p on p.id = r.player_id where r.round = ?",
            (round_,),
        ).fetchall()

    def rounds(self) -> list[int]:
        return [r[0] for r in self.conn.execute("select distinct round from results order by round")]

    def save_feedback(self, round_: int, player_id: str, presentation: int, game: int, comment: str) -> None:
        # One answer per player per workshop; sending again replaces it.
        self.conn.execute(
            "insert into feedback (round, player_id, presentation, game, comment, updated_at) "
            "values (?, ?, ?, ?, ?, ?) on conflict(round, player_id) do update set "
            "presentation = excluded.presentation, game = excluded.game, "
            "comment = excluded.comment, updated_at = excluded.updated_at",
            (round_, player_id, presentation, game, comment, time.time()),
        )

    def get_feedback(self, round_: int, player_id: str) -> dict | None:
        row = self.conn.execute(
            "select presentation, game, comment from feedback where round = ? and player_id = ?",
            (round_, player_id),
        ).fetchone()
        return dict(row) if row else None

    def all_feedback(self, round_: int) -> list[dict]:
        # No player IDs or nicknames: the host sees the answers anonymously.
        rows = self.conn.execute(
            "select presentation, game, comment, updated_at from feedback where round = ? "
            "order by updated_at desc",
            (round_,),
        )
        return [dict(r) for r in rows]
