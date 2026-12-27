import asyncio
import json
import os
import random
import time
from aiohttp import web, WSMsgType

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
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

# --- phone screen share signaling state ---
phone_ws = None
viewer_ws = set()
phone_online = False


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
    p = state["players"].get(name)
    if not p:
        p = {"coins": START_COINS, "stone": 0, "raids_defended": 0, "harvests": 0}
        state["players"][name] = p
    else:
        if "coins" not in p:
            p["coins"] = START_COINS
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


# ==========================================
# PHONE SCREEN SHARE SIGNALING
# ==========================================

async def phone_ws_handler(request):
    global phone_ws, phone_online
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    phone_ws = ws
    phone_online = True
    add_event("📱 Phone stream connected!", "#4cff8c")
    await broadcast()

    for viewer in list(viewer_ws):
        try:
            await ws.send_str(json.dumps({"type": "viewer_joined"}))
            break
        except Exception:
            pass

    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                for viewer in list(viewer_ws):
                    try:
                        await viewer.send_str(msg.data)
                    except Exception:
                        viewer_ws.discard(viewer)
    except Exception:
        pass
    finally:
        phone_ws = None
        phone_online = False
        add_event("📱 Phone stream ended.", "#ffd166")
        await broadcast()
    return ws


async def viewer_ws_handler(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    viewer_ws.add(ws)

    if phone_ws is not None:
        try:
            await phone_ws.send_str(json.dumps({"type": "viewer_joined"}))
        except Exception:
            pass

    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT and phone_ws is not None:
                try:
                    await phone_ws.send_str(msg.data)
                except Exception:
                    pass
    except Exception:
        pass
    finally:
        viewer_ws.discard(ws)
    return ws


async def phone_status_handler(request):
    return web.json_response({"online": phone_online})


# ==========================================
# ISLAND LOGIC
# ==========================================

def grow_island():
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
    if all(pl["building"] for pl in state["plots"]):
        return grow_island()
    return False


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

        elif cmd == "coins":
            return web.json_response({"ok": True, "coins": p["coins"], "stone": p["stone"]})

        else:
            return err("unknown cmd — try !build / !harvest / !mine / !collect / !coins")

        if changed:
            save_state()

    if changed:
        await broadcast()

    return web.json_response({"ok": True})


# ==========================================
# TICK LOOP — houses + raids
# ==========================================

RAID_TYPES = [
    {"name": "Wolves",  "icon": "🐺", "base_damage": 18},
    {"name": "Storm",   "icon": "⛈️", "base_damage": 14},
    {"name": "Pirates", "icon": "🏴‍☠️", "base_damage": 22},
]


async def tick_loop():
    while True:
        await asyncio.sleep(3)
        now = time.time()
        changed = False

        for pl in state["plots"]:
            if pl["building"] == "house":
                stored = pl.get("stored", 0)
                if stored < HOUSE_CAP:
                    prog = pl.get("house_prog", 0) + 3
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

        if state["raid_active"] and now >= state["raid_active"]["ends_at"]:
            damage = state["raid_active"]["damage"]
            raiders = state["raid_active"]
            builders = sorted(set(pl["builder"] for pl in state["plots"] if pl["builder"]))
            if builders:
                share = max(1, 30 // len(builders))
                for name in builders:
                    ensure_player(name)["coins"] += share
                    state["players"][name]["raids_defended"] += 1
                add_event(f"🛡️ {raiders['name']} repelled by {len(builders)} defenders — {share} coins each", "#4cff8c")
            else:
                add_event(f"💀 {raiders['name']} swept the empty island!", "#ff4c4c")
            for _ in range(min(damage // 4 + 1, len(state["plots"]))):
                crops = [pl for pl in state["plots"] if pl["building"] in CROPS]
                if not crops:
                    break
                pl = random.choice(crops)
                pl["building"] = None
                pl["builder"] = None
                pl["ready_at"] = 0
                add_event("💥 A crop was destroyed!", "#ff7b54")
            state["raid_active"] = None
            state["next_raid_at"] = now + random.uniform(RAID_MIN, RAID_MAX)
            changed = True

        if changed:
            save_state()
            await broadcast()


# ==========================================
# PAGE + STATUS HANDLERS
# ==========================================

async def index_handler(request):
    path = os.path.join(BASE_DIR, "island.html")
    if not os.path.exists(path):
        return web.Response(text="island.html not found", status=404)
    return web.FileResponse(path, headers={"Cache-Control": "no-cache"})


async def phone_page_handler(request):
    path = os.path.join(BASE_DIR, "phone.html")
    if not os.path.exists(path):
        return web.Response(text="phone.html not found", status=404)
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
    app.router.add_get("/phone", phone_page_handler)
    app.router.add_get("/ws", ws_handler)
    app.router.add_post("/command", command_handler)
    app.router.add_get("/status", status_handler)
    app.router.add_get("/phone_ws", phone_ws_handler)
    app.router.add_get("/viewer_ws", viewer_ws_handler)
    app.router.add_get("/phone_status", phone_status_handler)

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