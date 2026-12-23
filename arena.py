import asyncio
import os
import random
import time
from aiohttp import web

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HOST = "0.0.0.0"
PORT = int(os.getenv("PORT", "8080"))

ROUND_SECONDS = 90
AUTO_RESET_SECONDS = 1800
MIN_PLAYERS = 10

ARENA_CLASSES = {
    "brute":    {"hp": 120, "dmg": (15, 30), "color": "#ff7b54", "icon": "🛡️"},
    "assassin": {"hp": 80,  "dmg": (20, 40), "color": "#ff4c7c", "icon": "🗡️"},
    "mage":     {"hp": 85,  "dmg": (18, 35), "color": "#9b5cff", "icon": "🔮"},
    "tank":     {"hp": 150, "dmg": (8, 18),  "color": "#4cc9f0", "icon": "🏰"},
    "rogue":    {"hp": 95,  "dmg": (14, 28), "color": "#ffd166", "icon": "🎭"},
}


@web.middleware
async def cors_middleware(request, handler):
    if request.method == "OPTIONS":
        resp = web.Response()
    else:
        try:
            resp = await handler(request)
        except web.HTTPException as e:
            resp = e
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


class ArenaServer:
    def __init__(self):
        self.app = web.Application(middlewares=[cors_middleware])
        self.app["ws_clients"] = set()
        self.app["players"] = {}
        self.app["state"] = {"status": "waiting", "winner": None, "roundEndsAt": 0}
        self.app["round"] = 0
        self.app["events"] = []
        self.app["event_id"] = 0
        self.app["hazards"] = []
        self.app["last_action"] = {}
        self._hazard_task = None
        self._tick_task = None
        self._reset_task = None

    def payload(self):
        return {
            "status": self.app["state"]["status"],
            "winner": self.app["state"]["winner"],
            "players": self.app["players"],
            "events": self.app["events"][-10:],
            "hazards": self.app["hazards"],
            "roundEndsAt": self.app["state"]["roundEndsAt"],
        }

    def add_event(self, text, color="#4cc9f0"):
        self.app["event_id"] += 1
        self.app["events"].append({"id": self.app["event_id"], "text": text, "color": color})
        self.app["events"] = self.app["events"][-20:]

    async def broadcast(self):
        if not self.app["ws_clients"]:
            return
        payload = self.payload()
        dead = []
        for ws in list(self.app["ws_clients"]):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.app["ws_clients"].discard(ws)

    def _alive(self):
        return [p for p, d in self.app["players"].items() if d["hp"] > 0]

    def _finish(self, winner, text, color):
        st = self.app["state"]
        st["status"] = "finished"
        st["winner"] = winner or "No one"
        self.app["round"] += 1
        self.add_event(text, color)
        self._schedule_auto_reset()

    def _check_win(self):
        if self.app["state"]["status"] != "active":
            return False
        alive = self._alive()
        if len(alive) > 1:
            return False
        if alive:
            self._finish(alive[0], f"🏆 {alive[0]} wins the Krypton Arena!", "#ffd166")
        else:
            self._finish(None, "💀 Everyone died! No winner.", "#ff4c4c")
        return True

    def _apply_damage(self, attacker, target, dmg, ignore_shield=False):
        p = self.app["players"][target]
        if not ignore_shield and p["shield"] > 0:
            absorbed = min(p["shield"], dmg)
            p["shield"] -= absorbed
            dmg -= absorbed
        p["hp"] = max(0, p["hp"] - dmg)
        if p["hp"] <= 0 and attacker and attacker != target and attacker in self.app["players"]:
            self.app["players"][attacker]["kills"] += 1

    def _reset_state(self, message):
        if self._reset_task and self._reset_task is not asyncio.current_task():
            self._reset_task.cancel()
        self._reset_task = None
        self.app["players"].clear()
        self.app["last_action"].clear()
        self.app["hazards"].clear()
        self.app["state"] = {"status": "waiting", "winner": None, "roundEndsAt": 0}
        self.app["events"].clear()
        self.add_event(message, "#4cc9f0")

    def _schedule_auto_reset(self):
        if self._reset_task:
            self._reset_task.cancel()
        self._reset_task = asyncio.create_task(self._auto_reset_after(AUTO_RESET_SECONDS))

    async def _auto_reset_after(self, seconds):
        await asyncio.sleep(seconds)
        if self.app["state"]["status"] == "finished":
            print("⏰ Auto-resetting after 30 min.")
            self._reset_state("🔄 Arena auto-reset. Type !join to play!")
            await self.broadcast()

    def _gate(self, user, action, cooldown, needs_target=False):
        if self.app["state"]["status"] != "active":
            return "not active"
        p = self.app["players"].get(user)
        if p is None:
            return "not in arena"
        if p["hp"] <= 0:
            return "dead"
        if needs_target and not [x for x in self._alive() if x != user]:
            return "no targets"
        now = time.monotonic()
        if now - self.app["last_action"].get((user, action), float("-inf")) < cooldown:
            return "cooldown"
        self.app["last_action"][(user, action)] = now
        return None

    def _random_target(self, user):
        return random.choice([p for p in self._alive() if p != user])

    async def ws_handler(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.app["ws_clients"].add(ws)
        await ws.send_json(self.payload())
        try:
            async for _ in ws:
                pass
        except Exception:
            pass
        finally:
            self.app["ws_clients"].discard(ws)
        return ws

    async def command_handler(self, request):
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

        if cmd == "join":
            if self.app["state"]["status"] == "finished":
                return err("round finished")
            if user in self.app["players"]:
                return err("already joined")
            cls_key = random.choice(list(ARENA_CLASSES.keys()))
            cls = ARENA_CLASSES[cls_key]
            self.app["players"][user] = {
                "x": random.randint(200, 1700),
                "y": random.randint(200, 850),
                "hp": cls["hp"], "max_hp": cls["hp"],
                "color": cls["color"], "class": cls_key,
                "shield": 0, "poison": 0, "kills": 0,
            }
            self.add_event(f"{user} joined as {cls['icon']} {cls_key.upper()}!", cls["color"])
            if len(self.app["players"]) >= MIN_PLAYERS and self.app["state"]["status"] == "waiting":
                self.app["state"]["status"] = "active"
                self.app["state"]["roundEndsAt"] = int(time.time()) + ROUND_SECONDS
                self.add_event("⚔️ FIGHT!", "#ff4c4c")
            await self.broadcast()
            return web.json_response({"ok": True, "class": cls_key})

        if cmd in ("attack", "smash"):
            smash = cmd == "smash"
            e = self._gate(user, cmd, 15 if smash else 4, needs_target=True)
            if e:
                return err(e)
            target = self._random_target(user)
            if smash:
                dmg = random.randint(35, 55)
                self.add_event(f"💥 {user} SMASHED {target} for {dmg}!", "#ff2b2b")
            else:
                dmg = random.randint(*ARENA_CLASSES[self.app["players"][user]["class"]]["dmg"])
                self.add_event(f"{user} hit {target} for {dmg}", "#ff7b54")
            self._apply_damage(user, target, dmg)
            finished = self._check_win()
            await self.broadcast()
            return web.json_response({
                "ok": True, "target": target, "damage": dmg,
                "winner": self.app["state"]["winner"] if finished else None,
            })

        if cmd == "heal":
            e = self._gate(user, "heal", 20)
            if e:
                return err(e)
            heal = random.randint(18, 30)
            p = self.app["players"][user]
            p["hp"] = min(p["max_hp"], p["hp"] + heal)
            self.add_event(f"💚 {user} healed for {heal}", "#4cff8c")
            await self.broadcast()
            return web.json_response({"ok": True, "healed": heal})

        if cmd == "shield":
            e = self._gate(user, "shield", 18)
            if e:
                return err(e)
            self.app["players"][user]["shield"] = 30
            self.add_event(f"🛡️ {user} raised a shield (30)", "#4cc9f0")
            await self.broadcast()
            return web.json_response({"ok": True, "shield": 30})

        if cmd == "poison":
            e = self._gate(user, "poison", 14, needs_target=True)
            if e:
                return err(e)
            target = self._random_target(user)
            self.app["players"][target]["poison"] = 4
            self.add_event(f"☠️ {user} poisoned {target}!", "#8aff6b")
            await self.broadcast()
            return web.json_response({"ok": True, "target": target})

        if cmd == "dash":
            e = self._gate(user, "dash", 10)
            if e:
                return err(e)
            p = self.app["players"][user]
            p["x"] = random.randint(200, 1700)
            p["y"] = random.randint(200, 850)
            self.add_event(f"💨 {user} dashed!", "#ffd166")
            await self.broadcast()
            return web.json_response({"ok": True})

        if cmd == "reset":
            self._reset_state("🔄 Arena reset. Type !join to play!")
            await self.broadcast()
            return web.json_response({"ok": True})

        if cmd == "status":
            return web.json_response({
                "ok": True,
                "status": self.app["state"]["status"],
                "winner": self.app["state"]["winner"],
                "round": self.app["round"],
                "players": list(self.app["players"].keys()),
            })

        return web.json_response({"ok": False, "error": "unknown cmd"}, status=400)

    async def _hazard_loop(self):
        while True:
            await asyncio.sleep(15)
            if self.app["state"]["status"] != "active":
                continue
            hx = random.randint(200, 1700)
            hy = random.randint(200, 850)
            if random.random() < 0.5:
                self.app["hazards"] = [{"type": "meteor", "x": hx, "y": hy, "r": 120}]
                self.add_event("☄️ METEOR STRIKE!", "#ff2b2b")
                for name, p in self.app["players"].items():
                    if p["hp"] <= 0:
                        continue
                    dx, dy = p["x"] - hx, p["y"] - hy
                    if dx * dx + dy * dy < 120 * 120:
                        self._apply_damage(None, name, 15)
                        self.add_event(f"☄️ {name} was hit by the meteor!", "#ff7b54")
            else:
                self.app["hazards"] = [{"type": "heal", "x": hx, "y": hy, "r": 100}]
                self.add_event("💚 Healing zone appeared!", "#4cff8c")
                for name, p in self.app["players"].items():
                    if p["hp"] <= 0:
                        continue
                    dx, dy = p["x"] - hx, p["y"] - hy
                    if dx * dx + dy * dy < 100 * 100:
                        p["hp"] = min(p["max_hp"], p["hp"] + 20)
                        self.add_event(f"💚 {name} healed in the zone!", "#4cff8c")
            self._check_win()
            await self.broadcast()

    async def _tick_loop(self):
        while True:
            await asyncio.sleep(3)
            if self.app["state"]["status"] != "active":
                continue
            changed = False
            for name, p in self.app["players"].items():
                if p["hp"] > 0 and p["poison"] > 0:
                    p["poison"] -= 1
                    self._apply_damage(None, name, 5)
                    self.add_event(f"☠️ {name} took 5 poison damage", "#8aff6b")
                    changed = True
            if self._check_win():
                changed = True
            st = self.app["state"]
            if st["status"] == "active" and st["roundEndsAt"] and time.time() >= st["roundEndsAt"]:
                alive = self._alive()
                if alive:
                    top = max(alive, key=lambda n: self.app["players"][n]["hp"])
                    self._finish(top, f"⏱ Time's up! {top} wins!", "#ffd166")
                else:
                    self._finish(None, "⏱ Time's up! Nobody survived!", "#ff4c4c")
                changed = True
            if changed:
                await self.broadcast()

    async def index_handler(self, request):
        path = os.path.join(BASE_DIR, "arena.html")
        if not os.path.exists(path):
            return web.Response(text="arena.html not found", status=404)
        return web.FileResponse(path)

    async def version_handler(self, request):
        try:
            return web.json_response({"v": os.path.getmtime(os.path.join(BASE_DIR, "arena.html"))})
        except OSError:
            return web.json_response({"v": 0})

    async def health_handler(self, request):
        return web.json_response({"ok": True})


async def main():
    srv = ArenaServer()
    app = srv.app
    app.router.add_get("/", srv.index_handler)
    app.router.add_get("/ws", srv.ws_handler)
    app.router.add_post("/command", srv.command_handler)
    app.router.add_get("/status", srv.command_handler)  # optional GET alias
    app.router.add_get("/version", srv.version_handler)
    app.router.add_get("/health", srv.health_handler)

    srv._hazard_task = asyncio.create_task(srv._hazard_loop())
    srv._tick_task = asyncio.create_task(srv._tick_loop())

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, HOST, PORT)
    await site.start()
    print(f"🚀 Krypton Arena running on http://{HOST}:{PORT}")

    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())