"""Fake players for a load test. Run it, then open a level from /admin and watch.

    docker compose exec game python tools/loadtest.py --players 150

Each bot joins, plays whatever level is opened (flagging a random machine now and then) and
reports how late its ticks arrive. Afterwards press "New workshop" in /admin so the bots
don't stay on the leaderboard (their results are kept under the old workshop number).
"""

import argparse
import asyncio
import json
import random
import statistics
import time
import uuid

import websockets

lateness: list[float] = []
finished = 0


async def bot(url: str, n: int, stop: asyncio.Event) -> None:
    global finished
    async with websockets.connect(url) as ws:
        await ws.send(json.dumps({"type": "join", "nickname": f"loadtest-{n}", "playerId": f"loadtest-{uuid.uuid4()}"}))
        machines: list = []
        start = None
        while not stop.is_set():
            try:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=1))
            except asyncio.TimeoutError:
                continue
            kind = msg["type"]
            if kind == "level_start":
                machines = msg["machines"]
                start = time.monotonic()
            elif kind == "tick" and start and msg["t"] > 0:
                lateness.append(time.monotonic() - start - msg["t"])
                if random.random() < 0.03:
                    await ws.send(json.dumps({"type": "flag", "machine": random.choice(machines)}))
            elif kind == "level_end":
                finished += 1
                start = None
                if msg.get("startLevel"):
                    await ws.send(json.dumps({"type": "start"}))


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--players", type=int, default=100)
    parser.add_argument("--url", default="ws://localhost:8000/ws")
    parser.add_argument("--seconds", type=int, default=240, help="how long to keep the bots connected")
    args = parser.parse_args()

    stop = asyncio.Event()
    tasks = [asyncio.create_task(bot(args.url, i, stop)) for i in range(args.players)]
    print(f"{args.players} bots connected. Open a level in /admin now.")
    for _ in range(args.seconds // 10):
        await asyncio.sleep(10)
        if lateness:
            recent = sorted(lateness[-args.players * 10:])
            p95 = recent[int(len(recent) * 0.95) - 1]
            spread = p95 - statistics.median(recent)
            print(f"ticks received: {len(lateness)}, levels finished: {finished}, "
                  f"tick timing spread (p95 - median): {spread * 1000:.0f} ms")
    stop.set()
    await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
