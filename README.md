# Be the Model

A workshop game where players race a trained anomaly detector at spotting machine faults. Three levels of 3 minutes each: spot it, check the context, act on it.

## Run it

```bash
cp .env.example .env        # then set ADMIN_PASSWORD
docker compose up -d --build
```

- Players: `http://<host>:8000/`
- Host dashboard: `http://<host>:8000/admin`. Your browser asks for a login: any username, and the password from `.env`.

Results are saved in `data/game.db` (SQLite), outside the container, so they survive restarts and rebuilds. After changing `.env`, run `docker compose up -d` again.

On startup the model trains and plays all three levels (about 2 seconds). Its scores show up in the logs: `docker compose logs game`.

## Running a workshop

1. Show the join link or QR code. Players enter a nickname and wait.
2. In `/admin`, press **Open level 1**. Everyone who is waiting starts at once.
3. When everyone has their results, press **Open level 2**, and later **Open level 3**. Players see a short guide to what's new in that level under their results, with a "Start level N" button, so everyone starts once they've read it. Players still busy with the previous level get the same button when they finish.
4. **Projector view** hides the host controls and the hidden nicknames, so you can put the leaderboard on the big screen. Press Esc to leave it.
5. **Hide** takes an offensive nickname off the leaderboard. That player can keep playing.
6. After level 3, players get a short feedback poll under their results: a 1–5 rating for the presentation and for the game, plus an optional comment. The answers show at the bottom of `/admin`, without nicknames, and never in projector view. Players can change their answer until you start a new workshop.
7. Before the next group, press **New workshop**. Everyone goes back to the nickname screen. Older results stay saved: choose them under "Workshop".

Each player plays each level once per workshop, and only the first attempt counts. Refreshing the page resumes the run. A server restart ends any level in progress, though finished results are kept.

## Load test

```bash
docker compose exec game python tools/loadtest.py --players 150
```

Then open a level in `/admin`. Bots join as `loadtest-N`, so press **New workshop** afterwards. Run it on the real server through the tunnel too: change `--url` to `wss://<your-domain>/ws`.

## Backup on a laptop

The same `docker compose up -d --build` works on any machine with Docker. Players on the same network join through `http://<laptop-ip>:8000/`.

## How it fits together

| Part | Where |
| --- | --- |
| Level scripts (timings, events, log messages) | `levels/level1.json` … `level3.json` |
| Game rules and scoring | `app/engine.py` |
| The model (anomaly detector trained only on normal data; reads temperatures and the indoor sensor, never the log) | `app/model.py` |
| Players, host controls, the one-second clock | `app/hub.py` |
| Database | `app/db.py` |
| Web server, WebSocket, admin login | `app/main.py` |
| Player pages | `frontend/` |
| Host dashboard | `admin/index.html` (only served after login) |

Each level's noise comes from its `seed`, so every player and the model see exactly the same data. Machine numbers are shuffled per player. Correct answers and upcoming events never reach the browser.

After editing a level file, restart the container. The model replays the levels on startup, so its scores always match the current scripts.

Event kinds you can use in a level file (`amount` is optional and sets the size):

| Kind | What the graph does | Fault? |
| --- | --- | --- |
| `creep` | Slowly builds up, faster and faster | Yes, breaks after 45 s |
| `climb` | Small jump, then keeps climbing (use with `rpm`) | Yes |
| `wobble` | Starts shaking, then climbs | Yes |
| `surge` | Climbs fast straight away | Yes |
| `spike` | 3-second spike | No |
| `bump` | Rises for 15 s, then falls back | No |
| `settle` | Warms a few degrees, then stays flat (use with `rpm` and a log line) | No |
| `jitter` | Shakes for 40 s without climbing (a bad sensor, explain it in the log) | No |
| `warm` | Every machine warms 3 °C over 20 s (use with `indoor` and a log line) | No |

The model can't read the log, so `bump`, `settle` and `jitter` fool it. That's where players can beat it.

## Frontend without the server

```bash
python3 -m http.server 8000 -d frontend
```

Open http://localhost:8000/?mock&speed=5 to use the in-browser mock server, with fake events, for UI work. The real server doesn't serve the mock unless `ENABLE_MOCK=1` is set.

## Message contract

Server → browser (JSON, `type` field):

| type | fields |
| --- | --- |
| `waiting` | `level`, `title`, `done`, `feedback` (when `done`) |
| `level_start` | `level`, `title`, `duration`, `yRange`, `controls: {log, engineers}`, `machines: [id]`, `history: {id: [[t, temp]]}` |
| `tick` | `t`, `score`, `stats: [{label, value}]`, `engineers: [{name, machine, secondsLeft, total}]`, `machines: {id: {temp, rpm, status, flaggedAt, canFlag, canSend, canTurnOff}}` |
| `log` | `t`, `kind: engineer \| system \| you`, `text` |
| `flag_result` | `machine`, `correct`, `t` (levels 1–2 only) |
| `level_end` | `level`, `nextLevel`, `startLevel`, `duration`, `yRange`, `you`/`model: {caught, faults, falseAlarms, avgDetect, score}`, `totals`, `replays: [{machine, temps, youAt, modelAt}]`, `feedback: {answer}` (level 3 only) |
| `feedback_saved` | `answer: {presentation, game, comment}` |
| `reset` | the host started a new workshop |

Browser → server: `join {nickname, playerId}`, `start`, `flag {machine}`, `send_engineer {machine}`, `turn_off {machine}`, `feedback {presentation, game, comment}` (ratings 1–5).
