"""FastAPI app: serves the game, the WebSocket and the password-protected host dashboard."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, WebSocket
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import model
from .db import DB
from .engine import load_level
from .hub import Hub

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
ADMIN_PAGE = ROOT / "admin" / "index.html"
hub: Hub


@asynccontextmanager
async def lifespan(_: FastAPI):
    global hub
    levels = {n: load_level(n) for n in (1, 2, 3)}
    logging.getLogger("startup").info("Training the model and letting it play the levels...")
    results = await asyncio.to_thread(model.compute, levels)
    hub = Hub(DB(Path(os.environ.get("DB_PATH", ROOT / "data" / "game.db"))), levels, results)
    if not os.environ.get("ADMIN_PASSWORD"):
        logging.getLogger("startup").warning("ADMIN_PASSWORD is not set: /admin is locked until you set it in .env")
    task = asyncio.create_task(hub.tick_loop())
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


# ---- players -------------------------------------------------------------------------------

@app.websocket("/ws")
async def websocket(ws: WebSocket):
    await ws.accept()
    player = None
    try:
        while True:
            msg = await ws.receive_json()
            if not isinstance(msg, dict):
                continue
            if msg.get("type") == "join":
                player = await hub.join(ws, msg)
            elif player:
                await hub.handle(player, msg)
    except Exception:
        pass    # disconnects and junk input both end up here
    finally:
        if player and player.ws is ws:
            player.ws = None


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/js/mock-server.js")
def mock_server():
    # The mock is for frontend development only; keep it away from students' dev tools.
    if os.environ.get("ENABLE_MOCK") != "1":
        raise HTTPException(404)
    return FileResponse(FRONTEND / "js" / "mock-server.js", media_type="text/javascript")


# ---- host dashboard (HTTP Basic auth, password from .env) ---------------------------------

security = HTTPBasic(realm="Be the Model host")


def require_admin(creds: HTTPBasicCredentials = Depends(security)) -> None:
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not password:
        raise HTTPException(503, "Set ADMIN_PASSWORD in .env and restart the server.")
    if not secrets.compare_digest(creds.password.encode(), password.encode()):
        raise HTTPException(401, "Wrong password", headers={"WWW-Authenticate": 'Basic realm="Be the Model host"'})


admin = [Depends(require_admin)]


@app.get("/admin", dependencies=admin)
def admin_page():
    return FileResponse(ADMIN_PAGE, headers={"Cache-Control": "no-store"})


@app.get("/api/admin/state", dependencies=admin)
def admin_state(round: int | None = None):
    r = round or hub.round
    return {**hub.status(), "viewRound": r, "rounds": sorted(set(hub.db.rounds()) | {hub.round}),
            "boards": hub.leaderboards(r), "feedback": hub.db.all_feedback(r)}


@app.post("/api/admin/open/{level}", dependencies=admin)
async def admin_open(level: int):
    if level not in (1, 2, 3):
        raise HTTPException(400, "Level must be 1, 2 or 3")
    await hub.open(level)
    return hub.status()


@app.post("/api/admin/new-round", dependencies=admin)
async def admin_new_round():
    await hub.new_round()
    return hub.status()


class Hidden(BaseModel):
    hidden: bool


@app.post("/api/admin/players/{player_id}/hidden", dependencies=admin)
def admin_hide(player_id: str, body: Hidden):
    hub.db.set_hidden(player_id, body.hidden)
    return {"ok": True}


# Everything else is the game itself. Mounted last so the routes above win.
app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
