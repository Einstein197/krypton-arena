import asyncio
import json
import os
import random
import time
import traceback
from aiohttp import web

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Save on the Fly volume when it exists, otherwise next to this file (your PC)
DATA_DIR = "/data" if os.path.isdir("/data") else BASE_DIR
DATA_FILE = os.path.join(DATA_DIR, "island_state.json")
HOST = "0.0.0.0"
PORT = int(os.getenv("PORT", "8080"))

START_ROWS, START_COLS = 4, 4
MAX_ROWS, MAX_COLS = 12, 12

CROPS = {
    "wheat":   {"grow": 300,  "yield": 5,  "icon": "🌾"},
    "corn":    {"grow": 600,  "yield": 12, "icon": "🌽"},
    "pumpkin": {"grow": 1200, "yield": 30, "icon": "🎃"},
}
MINE_TIME = 300
MINE_YIELD = 8
HOUSE_RATE = 180
HOUSE_CAP = 20
RAID_MIN = 480
RAID_MAX = 900

COSTS = {
    "wheat":   5,
    "corn":    10,
    "pumpkin": 20,
    "mine":    25,
    "house":   40,
    "wall":    30,
    "tower":   50,
}
EXPAND_COST = 60
START_COINS = 100


def new_plot():
    return {"building": None, "ready_at": 0, "stored": 0, "house_prog": 0, "builder": None}


def fresh_state():
    rows, cols = START_ROWS, START_COLS
    return {
        "rows": rows,
        "cols": cols,
        "plots": [new_plot() for _ in range(rows * cols)],
        "players": {},
        "next_raid_at": time.time() + 600,
        "raid_active": None,
        "events": [],
        "event_id": 0,
        "last_save": time.time(),
    }


def load_state():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for pl in data.get("plots", []):
                pl.pop("owner", None)
                pl.setdefault("builder", None)
                pl.setdefault("house_prog", 0)
            return data
        except Exception as e:
            print("load_state failed:", e)
    return None


state = load_state() or fresh_state()
ws_clients = set()
lock = asyncio.Lock()


def save_state():
    try:
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, separators=(",", ":"))
        os.replace(tmp, DATA_FILE)
        state["last_save"] = time.time()
    except Exception as e:
        print("save_state failed:", e)


def add_event(text, color="#ffd166"):
    state["event_id"] += 1
    state["events"].append({"id": state["event_id"], "text": text, "color": color})
    del state["events"][:-25]


def ensure_player(name):
    p = state["players"].setdefault(name, {})
    # fill in anything missing, including on old saved players
    p.setdefault("coins", START_COINS)
    p.setdefault("stone", 0)
    p.setdefault("raids_defended", 0)
    p.setdefault("harvests", 0)
    p.pop("kryptonites", None)
    return p


def payload():
    now = time.time()
    plots = []
    for pl in state["plots"]:
        b = pl["building"]
        ready = False
        ready_in = 0
        if b and pl.get("ready_at"):
            if now < pl["ready_at"]:
                ready_in = int(pl["ready_at"] - now)
            else:
                ready = True
        plots.append({
            "building": b,
            "builder": pl.get("builder"),
            "ready": ready,
            "ready_in": ready_in,
            "stored": pl.get("stored", 0),
        })
    return {
        "rows": state["rows"],
        "cols": state["cols"],
        "plots": plots,
        "players": state["players"],
        "next_raid_in": max(0, int(state["next_raid_at"] - now)),
        "raid": state["raid_active"],
        "events": state["events"][-10:],
        "time": now,
    }


async def broadcast():
    if not ws_clients:
        return
    p = payload()
    dead = []
    for ws in list(ws_clients):
        try:
            await ws.send_json(p)
        except Exception:
            dead.append(ws)
    for ws in dead:
        ws_clients.discard(ws)


async def ws_handler(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    ws_clients.add(ws)
    await ws.send_json(payload())
    try:
        async for _ in ws:
            pass
    except Exception:
        pass
    finally:
        ws_clients.discard(ws)
    return ws


def grow_island():
    """Grow by one column (until 12 cols) then one row (until 12 rows)."""
    if state["cols"] < MAX_COLS:
        state["cols"] += 1
        for r in range(state["rows"]):
            state["plots"].insert(r * state["cols"] + state["cols"] - 1, new_plot())
        add_event(f"🌍 Island auto-expanded! Now {state['rows']}×{state['cols']}", "#4cc9f0")
        return True
    if state["rows"] < MAX_ROWS:
        state["rows"] += 1
        for _ in range(state["cols"]):
            state["plots"].append(new_plot())
        add_event(f"🌍 Island auto-expanded! Now {state['rows']}×{state['cols']}", "#4cc9f0")
        return True
    return False


def maybe_auto_expand():
    """If there are no empty plots left, grow the island."""
    if all(pl["building"] for pl in state["plots"]):
        return grow_island()
    return False


# --------------------------------------------------------------------

async def command_handler(request):
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "bad request"}, status=400)

    user = data.get("user")
    cmd = data.get("cmd")
    if not user or not cmd:
        return web.json_response({"ok": False, "error": "bad request"}, status=400)

    def err(e):
        return web.json_response({"ok": False, "error": e})

    async with lock:
        p = ensure_player(user)
        now = time.time()
        changed = False

        if cmd == "build":
            r, c, b = data.get("row"), data.get("col"), data.get("building")
            if r is None or c is None or not b:
                return err("usage: !build <row> <col> <wheat|corn|pumpkin|mine|house|wall|tower>")
            if b not in COSTS:
                return err("unknown building")
            r, c = int(r) - 1, int(c) - 1
            if not (0 <= r < state["rows"] and 0 <= c < state["cols"]):
                return err("out of bounds")
            idx = r * state["cols"] + c
            plot = state["plots"][idx]
            if plot["building"]:
                return err(f"plot ({r+1},{c+1}) already has {plot['building']}")
            cost = COSTS[b]
            if p["coins"] < cost:
                return err(f"need {cost} coins (have {p['coins']})")
            p["coins"] -= cost
            plot["building"] = b
            plot["builder"] = user
            if b in CROPS:
                plot["ready_at"] = now + CROPS[b]["grow"]
            elif b == "mine":
                plot["ready_at"] = now + MINE_TIME
            elif b == "house":
                plot["ready_at"] = 0
                plot["stored"] = 0
                plot["house_prog"] = 0
            add_event(f"🏗️ {user} built {b} at ({r+1},{c+1}) for {cost} coins", "#4cff8c")
            changed = True

            # auto-expand if the island is now full
            if maybe_auto_expand():
                changed = True

        elif cmd == "harvest":
            r, c = data.get("row"), data.get("col")
            if r is None or c is None:
                return err("usage: !harvest <row> <col>")
            r, c = int(r) - 1, int(c) - 1
            if not (0 <= r < state["rows"] and 0 <= c < state["cols"]):
                return err("out of bounds")
            idx = r * state["cols"] + c
            plot = state["plots"][idx]
            b = plot["building"]
            if b not in CROPS:
                return err("nothing to harvest — only crops can be harvested")
            if now < (plot["ready_at"] or 0):
                return err(f"not ready — {int(plot['ready_at']-now)}s left")
            gain = CROPS[b]["yield"]
            p["coins"] += gain
            p["harvests"] += 1
            plot["building"] = None
            plot["builder"] = None
            plot["ready_at"] = 0
            add_event(f"🌾 {user} harvested {b} for {gain} coins", "#ffd166")
            changed = True

        elif cmd == "mine":
            r, c = data.get("row"), data.get("col")
            if r is None or c is None:
                return err("usage: !mine <row> <col>")
            r, c = int(r) - 1, int(c) - 1
            if not (0 <= r < state["rows"] and 0 <= c < state["cols"]):
                return err("out of bounds")
            idx = r * state["cols"] + c
            plot = state["plots"][idx]
            if plot["building"] != "mine":
                return err("not a mine")
            if now < (plot["ready_at"] or 0):
                return err(f"mine filling — {int(plot['ready_at']-now)}s left")
            gain = MINE_YIELD
            p["stone"] += gain
            plot["ready_at"] = now + MINE_TIME
            add_event(f"⛏️ {user} mined {gain} stone", "#a0a0ff")
            changed = True

        elif cmd == "collect":
            r, c = data.get("row"), data.get("col")
            if r is None or c is None:
                return err("usage: !collect <row> <col>")
            r, c = int(r) - 1, int(c) - 1
            if not (0 <= r < state["rows"] and 0 <= c < state["cols"]):
                return err("out of bounds")
            idx = r * state["cols"] + c
            plot = state["plots"][idx]
            if plot["building"] != "house":
                return err("not a house")
            stored = plot.get("stored", 0)
            if stored <= 0:
                return err("house has nothing stored yet")
            p["coins"] += stored
            plot["stored"] = 0
            add_event(f"🏠 {user} collected {stored} coins from house", "#ffd166")
            changed = True

        elif cmd == "expand":
            if state["rows"] >= MAX_ROWS and state["cols"] >= MAX_COLS:
                return err("island is already at max size")
            if p["stone"] < EXPAND_COST:
                return err(f"need {EXPAND_COST} stone (have {p['stone']})")
            p["stone"] -= EXPAND_COST
            if grow_island():
                changed = True

        elif cmd == "coins":
            return web.json_response({"ok": True, "coins": p["coins"], "stone": p["stone"]})

        else:
            return err("unknown cmd — try !build / !harvest / !mine / !collect / !expand / !coins")

        if changed:
            save_state()

    if changed:
        await broadcast()

    return web.json_response({"ok": True})


# --------------------------------------------------------------------
RAID_TYPES = [
    {"name": "Wolves",  "icon": "🐺", "base_damage": 18},
    {"name": "Storm",   "icon": "⛈️", "base_damage": 14},
    {"name": "Pirates", "icon": "🏴‍☠️", "base_damage": 22},
]


def tick():
    now = time.time()
    changed = False

    for pl in state["plots"]:
        if pl["building"] == "house":
            stored = pl.get("stored", 0)
            if stored < HOUSE_CAP:
                prog = pl.get("house_prog", 0) + 1
                if prog >= HOUSE_RATE:
                    add = prog // HOUSE_RATE
                    prog -= add * HOUSE_RATE
                    pl["stored"] = min(HOUSE_CAP, stored + add)
                    changed = True
                pl["house_prog"] = prog

    if not state["raid_active"] and now >= state["next_raid_at"]:
        rt = random.choice(RAID_TYPES)
        walls = sum(1 for pl in state["plots"] if pl["building"] == "wall")
        towers = sum(1 for pl in state["plots"] if pl["building"] == "tower")
        damage = max(4, rt["base_damage"] - walls * 2 - towers * 3)
        state["raid_active"] = {
            "type": rt["name"], "icon": rt["icon"],
            "damage": damage, "ends_at": now + 90,
        }
        add_event(f"{rt['icon']} RAID: {rt['name']}! {damage} damage incoming — build walls or defend!", "#ff4c4c")
        changed = True

    raid = state["raid_active"]
    if raid and now >= raid["ends_at"]:
        # end the raid first, so an error below can't leave it stuck
        state["raid_active"] = None
        state["next_raid_at"] = now + random.uniform(RAID_MIN, RAID_MAX)
        changed = True

        builders = sorted(set(pl["builder"] for pl in state["plots"] if pl["builder"]))
        if builders:
            share = max(1, 30 // len(builders))
            for name in builders:
                p = ensure_player(name)
                p["coins"] += share
                p["raids_defended"] += 1
            add_event(f"🛡️ {raid['name']} repelled by {len(builders)} defenders — {share} coins each", "#4cff8c")
        else:
            add_event(f"💀 {raid['name']} swept the empty island!", "#ff4c4c")

        for _ in range(min(raid["damage"] // 4 + 1, len(state["plots"]))):
            crops = [pl for pl in state["plots"] if pl["building"] in CROPS]
            if not crops:
                break
            pl = random.choice(crops)
            pl["building"] = None
            pl["builder"] = None
            pl["ready_at"] = 0
            add_event("💥 A crop was destroyed!", "#ff7b54")

    return changed


async def tick_loop():
    while True:
        await asyncio.sleep(1)
        try:
            async with lock:
                if tick():
                    save_state()
            # send every second so the countdowns keep moving
            await broadcast()
        except Exception:
            traceback.print_exc()


async def index_handler(request):
    path = os.path.join(BASE_DIR, "island.html")
    if not os.path.exists(path):
        return web.Response(text="island.html not found", status=404)
    return web.FileResponse(path, headers={"Cache-Control": "no-cache"})


async def status_handler(request):
    return web.json_response({
        "ok": True,
        "rows": state["rows"],
        "cols": state["cols"],
        "plots": len(state["plots"]),
        "next_raid_in": max(0, int(state["next_raid_at"] - time.time())),
    })


async def main_async():
    app = web.Application()
    app.router.add_get("/", index_handler)
    app.router.add_get("/ws", ws_handler)
    app.router.add_post("/command", command_handler)
    app.router.add_get("/status", status_handler)

    tick_task = asyncio.create_task(tick_loop())

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, HOST, PORT)
    await site.start()
    print(f"🏝️ Krypton Isle running on http://{HOST}:{PORT} ({state['rows']}×{state['cols']})")

    try:
        await asyncio.Event().wait()
    finally:
        tick_task.cancel()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main_async())