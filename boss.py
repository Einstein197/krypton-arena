import asyncio
import hashlib
import hmac
import json
import os
import random
import time
from aiohttp import web, WSMsgType

import shop_items as shop
import christmas

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HOST = "0.0.0.0"
PORT = int(os.getenv("PORT", "8080"))

ROUND_SECONDS = 180
RESET_DELAY = 20
MIN_PLAYERS = 1
BASE_PLAYER_HP = 100

BOSS_SECRET = os.getenv("BOSS_SECRET", "")

BOSSES = [
    {"name": "Kraken",        "hp": 3000,  "icon": "🐙", "color": "#9b5cff", "attack_dmg": 20, "special_dmg": 60},
    {"name": "Volcano",       "hp": 4500,  "icon": "🌋", "color": "#ff5c2b", "attack_dmg": 25, "special_dmg": 70},
    {"name": "Frost Titan",   "hp": 6000,  "icon": "🧊", "color": "#4cc9f0", "attack_dmg": 30, "special_dmg": 80},
    {"name": "Shadow Lord",   "hp": 8000,  "icon": "👿", "color": "#a020f0", "attack_dmg": 35, "special_dmg": 90},
    {"name": "Golden Dragon", "hp": 10000, "icon": "🐉", "color": "#ffd166", "attack_dmg": 40, "special_dmg": 100},
]

ATTACK_CD = 4
HEAVY_CD = 20
DODGE_CD = 15
BOSS_ATTACK_INTERVAL = 6
BOSS_SPECIAL_INTERVAL = 25
SPECIAL_WARN_WINDOW = 4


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
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Boss-Secret"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


class BossServer:
    def __init__(self):
        self.app = web.Application(middlewares=[cors_middleware])
        self.app["ws_clients"] = set()
        self.app["players"] = {}
        self.app["boss"] = self._make_boss(0)
        self.app["state"] = {"status": "waiting", "roundEndsAt": 0, "result": None, "round": 0}
        self.app["events"] = []
        self.app["event_id"] = 0
        self.app["last_action"] = {}
        self.app["boss_cooldowns"] = {"next_attack": 0, "next_special": 0, "special_target": None}
        self.app["damage_log"] = []
        self._tick_task = None
        self._reset_task = None

        self.app["phone_ws"] = None
        self.app["viewer_ws"] = set()
        self.app["phone_online"] = False

    def _make_boss(self, idx):
        b = dict(BOSSES[idx % len(BOSSES)])
        b["hp"] = b["hp"]
        b["max_hp"] = b["hp"]
        b["index"] = idx
        b["state"] = "idle"
        b["attack_warn_until"] = 0
        b["special_target"] = None
        b["last_hit_by"] = None
        return b

    def add_event(self, text, color="#4cc9f0"):
        self.app["event_id"] += 1
        self.app["events"].append({"id": self.app["event_id"], "text": text, "color": color})
        self.app["events"] = self.app["events"][-20:]

    def payload(self):
        return {
            "status": self.app["state"]["status"],
            "roundEndsAt": self.app["state"]["roundEndsAt"],
            "result": self.app["state"]["result"],
            "boss": self.app["boss"],
            "players": self.app["players"],
            "events": self.app["events"][-10:],
            "round": self.app["state"]["round"],
            "phone_online": self.app["phone_online"],
        }

    async def broadcast(self):
        if not self.app["ws_clients"]:
            return
        p = self.payload()
        dead = []
        for ws in list(self.app["ws_clients"]):
            try:
                await ws.send_json(p)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.app["ws_clients"].discard(ws)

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

    # ---------- PHONE STREAM ----------
    async def phone_ws_handler(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.app["phone_ws"] = ws
        self.app["phone_online"] = True
        self.add_event("📱 Phone stream connected!", "#4cff8c")
        await self.broadcast()

        for viewer in list(self.app["viewer_ws"]):
            try:
                await ws.send_str(json.dumps({"type": "viewer_joined"}))
                break
            except Exception:
                pass

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    for viewer in list(self.app["viewer_ws"]):
                        try:
                            await viewer.send_str(msg.data)
                        except Exception:
                            self.app["viewer_ws"].discard(viewer)
        except Exception:
            pass
        finally:
            self.app["phone_ws"] = None
            self.app["phone_online"] = False
            self.add_event("📱 Phone stream ended.", "#ffd166")
            await self.broadcast()
        return ws

    async def viewer_ws_handler(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.app["viewer_ws"].add(ws)

        if self.app["phone_ws"] is not None:
            try:
                await self.app["phone_ws"].send_str(json.dumps({"type": "viewer_joined"}))
            except Exception:
                pass

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT and self.app["phone_ws"] is not None:
                    try:
                        await self.app["phone_ws"].send_str(msg.data)
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            self.app["viewer_ws"].discard(ws)
        return ws

    async def phone_status_handler(self, request):
        return web.json_response({"online": self.app["phone_online"]})

    # ---------- gear ----------
    def _sync_gear(self, user, gear):
        p = self.app["players"].get(user)
        if not p or not isinstance(gear, dict):
            return
        w = shop.get_item("weapon", gear.get("weapon"))
        a = shop.get_item("armor", gear.get("armor"))
        p["weapon_bonus"] = w["damage"] if w else 0
        p["weapon_icon"] = w["icon"] if w else ""
        p["reduction"] = a["reduction"] if a else 0
        p["armor_icon"] = a["icon"] if a else ""
        new_max = BASE_PLAYER_HP + (a["hp"] if a else 0)
        old_max = p["max_hp"]
        if new_max != old_max:
            p["max_hp"] = new_max
            if not p["dead"]:
                p["hp"] = min(new_max, p["hp"] + max(0, new_max - old_max))

    # ---------- damage ----------
    def _apply_boss_damage(self, user, dmg, heavy=False):
        boss = self.app["boss"]
        if boss["hp"] <= 0:
            return 0
        boss["hp"] = max(0, boss["hp"] - dmg)
        boss["last_hit_by"] = user
        p = self.app["players"].get(user)
        if p:
            p["damage_dealt"] = p.get("damage_dealt", 0) + dmg
        if boss["hp"] <= 0:
            self._finish_round(True, f"🏆 {boss['name']} defeated!")
        return dmg

    def _apply_player_damage(self, user, dmg):
        p = self.app["players"].get(user)
        if not p or p["dead"]:
            return False
        if p.get("dodging", False):
            p["dodging"] = False
            self.add_event(f"💨 {user} dodged the attack!", "#4cc9f0")
            return False
        reduction = p.get("reduction", 0)
        if reduction:
            dmg = max(1, round(dmg * (1 - reduction)))
        if p.get("shield", 0) > 0:
            absorbed = min(p["shield"], dmg)
            p["shield"] -= absorbed
            dmg -= absorbed
            if dmg <= 0:
                self.add_event(f"🛡️ {user}'s shield absorbed the hit!", "#4cc9f0")
                return False
        p["hp"] = max(0, p["hp"] - dmg)
        if p["hp"] <= 0:
            p["dead"] = True
            self.add_event(f"💀 {user} was knocked out!", "#ff4c4c")
        return True

    def _finish_round(self, won, message):
        st = self.app["state"]
        if st["status"] in ("won", "lost", "cooldown"):
            return
        st["status"] = "won" if won else "lost"
        st["result"] = message
        st["round"] += 1
        self.add_event(message, "#ffd166" if won else "#ff4c4c")
        self.app["boss"]["state"] = "dead" if won else "idle"
        if self._reset_task:
            self._reset_task.cancel()
        self._reset_task = asyncio.create_task(self._reset_after(RESET_DELAY))

    async def _reset_after(self, seconds):
        await asyncio.sleep(seconds)
        print("🔄 Boss reset — new boss incoming.")
        self._new_round()
        await self.broadcast()

    def _new_round(self):
        st = self.app["state"]
        st["status"] = "waiting"
        st["result"] = None
        st["roundEndsAt"] = 0
        self.app["players"] = {}
        self.app["last_action"] = {}
        self.app["events"] = []
        self.app["boss"] = self._make_boss(st["round"])
        self.app["boss_cooldowns"] = {"next_attack": 0, "next_special": 0, "special_target": None}
        self.add_event(f"⚔️ New boss incoming: {self.app['boss']['icon']} {self.app['boss']['name']}!", self.app["boss"]["color"])

    async def command_handler(self, request):
        gear = None
        if BOSS_SECRET:
            if not hmac.compare_digest(request.headers.get("X-Boss-Secret", ""), BOSS_SECRET):
                return web.json_response({"ok": False, "error": "unauthorized"}, status=403)
            trusted = True
        else:
            trusted = False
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

        if trusted:
            gear = data.get("gear")

        if cmd in ("attack", "heavy", "dodge", "heal") and user not in self.app["players"]:
            self.app["players"][user] = {
                "hp": 100, "max_hp": 100,
                "color": random.choice(["#ff7b54", "#4cff8c", "#4cc9f0", "#9b5cff", "#ffd166", "#ff69b4"]),
                "damage_dealt": 0, "shield": 0, "dodging": False, "dead": False,
            }
            self.add_event(f"⚔️ {user} joined the fight!", "#4cc9f0")
            if self.app["state"]["status"] == "waiting" and len(self.app["players"]) >= MIN_PLAYERS:
                self._start_round()

        if cmd in ("attack", "heavy", "dodge", "heal") and user in self.app["players"]:
            self._sync_gear(user, gear)

        if cmd == "join":
            if user in self.app["players"]:
                return err("already joined")
            if self.app["state"]["status"] != "waiting":
                return err("round in progress")
            self.app["players"][user] = {
                "hp": 100, "max_hp": 100,
                "color": random.choice(["#ff7b54", "#4cff8c", "#4cc9f0", "#9b5cff", "#ffd166", "#ff69b4"]),
                "damage_dealt": 0, "shield": 0, "dodging": False, "dead": False,
            }
            self.add_event(f"⚔️ {user} joined the fight!", "#4cc9f0")
            self._sync_gear(user, gear)
            if len(self.app["players"]) >= MIN_PLAYERS and self.app["state"]["status"] == "waiting":
                self._start_round()
            await self.broadcast()
            return web.json_response({"ok": True})

        if cmd == "attack":
            if self.app["state"]["status"] != "active":
                return err("not active")
            e = self._gate(user, "attack", ATTACK_CD)
            if e:
                return err(e)
            dmg = random.randint(8, 18) + self.app["players"][user].get("weapon_bonus", 0)
            self._apply_boss_damage(user, dmg)
            self.add_event(f"⚔️ {user} hit {self.app['boss']['name']} for {dmg}!", "#ff7b54")
            await self.broadcast()
            return web.json_response({"ok": True, "damage": dmg, "boss_hp": self.app["boss"]["hp"]})

        if cmd == "heavy":
            if self.app["state"]["status"] != "active":
                return err("not active")
            e = self._gate(user, "heavy", HEAVY_CD)
            if e:
                return err(e)
            dmg = random.randint(40, 70) + self.app["players"][user].get("weapon_bonus", 0) * shop.HEAVY_MULTIPLIER
            self._apply_boss_damage(user, dmg, heavy=True)
            self.add_event(f"💥 {user} HEAVY HIT for {dmg}!", "#ff2b2b")
            await self.broadcast()
            return web.json_response({"ok": True, "damage": dmg, "boss_hp": self.app["boss"]["hp"]})

        if cmd == "dodge":
            if self.app["state"]["status"] != "active":
                return err("not active")
            e = self._gate(user, "dodge", DODGE_CD)
            if e:
                return err(e)
            self.app["players"][user]["dodging"] = True
            self.app["players"][user]["shield"] = 30
            self.add_event(f"💨 {user} prepared a dodge!", "#4cc9f0")
            await self.broadcast()
            return web.json_response({"ok": True})

        if cmd == "heal":
            if self.app["state"]["status"] != "active":
                return err("not active")
            e = self._gate(user, "heal", 30)
            if e:
                return err(e)
            p = self.app["players"].get(user)
            if not p or p["dead"]:
                return err("dead")
            heal = random.randint(15, 25)
            p["hp"] = min(p["max_hp"], p["hp"] + heal)
            self.add_event(f"💚 {user} healed for {heal}", "#4cff8c")
            await self.broadcast()
            return web.json_response({"ok": True, "healed": heal})

        if cmd == "reset":
            self._new_round()
            await self.broadcast()
            return web.json_response({"ok": True})

        if cmd == "status":
            return web.json_response({
                "ok": True,
                "status": self.app["state"]["status"],
                "result": self.app["state"]["result"],
                "round": self.app["state"]["round"],
                "players": list(self.app["players"].keys()),
                "boss": {
                    "name": self.app["boss"]["name"],
                    "hp": self.app["boss"]["hp"],
                    "max_hp": self.app["boss"]["max_hp"],
                },
            })

        return web.json_response({"ok": False, "error": "unknown cmd"}, status=400)

    def _gate(self, user, action, cooldown):
        if user not in self.app["players"]:
            return "not in fight"
        p = self.app["players"][user]
        if p["dead"]:
            return "dead"
        now = time.monotonic()
        if now - self.app["last_action"].get((user, action), float("-inf")) < cooldown:
            return "cooldown"
        self.app["last_action"][(user, action)] = now
        return None

    def _start_round(self):
        st = self.app["state"]
        if st["status"] != "waiting":
            return
        st["status"] = "active"
        st["roundEndsAt"] = int(time.time()) + ROUND_SECONDS
        self.app["boss"]["state"] = "idle"
        self.app["boss_cooldowns"] = {
            "next_attack": time.monotonic() + BOSS_ATTACK_INTERVAL,
            "next_special": time.monotonic() + BOSS_SPECIAL_INTERVAL,
            "special_target": None,
        }
        self.add_event(f"⚔️ Fight starts against {self.app['boss']['icon']} {self.app['boss']['name']}!", "#ff4c4c")

    async def _tick_loop(self):
        while True:
            await asyncio.sleep(1)
            st = self.app["state"]
            if st["status"] != "active":
                continue
            now = time.monotonic()
            changed = False

            if st["roundEndsAt"] and time.time() >= st["roundEndsAt"]:
                self._finish_round(False, f"⏱ Time's up! {self.app['boss']['name']} survives!")
                changed = True

            boss = self.app["boss"]
            cd = self.app["boss_cooldowns"]

            if now >= cd["next_attack"] and boss["hp"] > 0:
                alive = [n for n, p in self.app["players"].items() if not p["dead"]]
                if alive:
                    target = random.choice(alive)
                    self._apply_player_damage(target, boss["attack_dmg"])
                    self.add_event(f"{boss['icon']} {boss['name']} hit {target} for {boss['attack_dmg']}!", "#ff2b2b")
                    changed = True
                cd["next_attack"] = now + BOSS_ATTACK_INTERVAL

            if now >= cd["next_special"] and boss["hp"] > 0 and boss["state"] != "special_warn":
                alive = [n for n, p in self.app["players"].items() if not p["dead"]]
                if alive:
                    target = random.choice(alive)
                    boss["state"] = "special_warn"
                    boss["special_target"] = target
                    boss["attack_warn_until"] = now + SPECIAL_WARN_WINDOW
                    self.add_event(f"⚠️ {boss['name']} is charging a HUGE attack on {target}! Type !dodge NOW!", "#ffd166")
                    changed = True
                cd["next_special"] = now + BOSS_SPECIAL_INTERVAL

            if boss["state"] == "special_warn" and now >= boss["attack_warn_until"]:
                target = boss["special_target"]
                if target and target in self.app["players"] and not self.app["players"][target]["dead"]:
                    self._apply_player_damage(target, boss["special_dmg"])
                    self.add_event(f"💥 {boss['name']} blasted {target} for {boss['special_dmg']}!", "#ff2b2b")
                boss["state"] = "idle"
                boss["special_target"] = None
                changed = True

            if self.app["players"] and all(p["dead"] for p in self.app["players"].values()):
                self._finish_round(False, "💀 Everyone was knocked out!")
                changed = True

            if changed:
                await self.broadcast()

    async def index_handler(self, request):
        path = os.path.join(BASE_DIR, "boss.html")
        if not os.path.exists(path):
            return web.Response(text="boss.html not found", status=404)
        return web.FileResponse(path, headers={"Cache-Control": "no-cache"})

    async def phone_page_handler(self, request):
        path = os.path.join(BASE_DIR, "phone.html")
        if not os.path.exists(path):
            return web.Response(text="phone.html not found", status=404)
        return web.FileResponse(path, headers={"Cache-Control": "no-cache"})

    async def version_handler(self, request):
        try:
            with open(os.path.join(BASE_DIR, "boss.html"), "rb") as f:
                v = hashlib.md5(f.read()).hexdigest()
            return web.json_response({"v": v}, headers={"Cache-Control": "no-store"})
        except OSError:
            return web.json_response({"v": "0"})


async def main_async():
    srv = BossServer()
    app = srv.app
    app["srv"] = srv

    app.router.add_get("/", srv.index_handler)
    app.router.add_get("/phone", srv.phone_page_handler)
    app.router.add_get("/ws", srv.ws_handler)
    app.router.add_post("/command", srv.command_handler)
    app.router.add_get("/version", srv.version_handler)
    app.router.add_get("/phone_ws", srv.phone_ws_handler)
    app.router.add_get("/viewer_ws", srv.viewer_ws_handler)
    app.router.add_get("/phone_status", srv.phone_status_handler)

    async def status_get(request):
        return web.json_response({
            "ok": True,
            "status": srv.app["state"]["status"],
            "result": srv.app["state"]["result"],
            "round": srv.app["state"]["round"],
            "players": list(srv.app["players"].keys()),
            "boss": {
                "name": srv.app["boss"]["name"],
                "hp": srv.app["boss"]["hp"],
                "max_hp": srv.app["boss"]["max_hp"],
            },
        })
    app.router.add_get("/status", status_get)

    # ---------- CHRISTMAS ROUTES (same port 8080) ----------
    async def christmas_page(request):
        path = os.path.join(BASE_DIR, "christmas.html")
        if not os.path.exists(path):
            return web.Response(text="christmas.html not found", status=404)
        return web.FileResponse(path, headers={"Cache-Control": "no-cache"})

    async def christmas_ws(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        christmas.ws_clients.add(ws)
        await ws.send_json(christmas.payload())
        try:
            async for _ in ws:
                pass
        except Exception:
            pass
        finally:
            christmas.ws_clients.discard(ws)
        return ws

    async def christmas_command(request):
        return await christmas.command_handler(request)

    async def christmas_enabled(request):
        return web.json_response({"enabled": os.getenv("CHRISTMAS_ENABLED", "1") != "0"})

    async def christmas_status(request):
        return web.json_response({
            "ok": True,
            "lit": sum(christmas.lights),
            "total": christmas.TOTAL_LIGHTS,
            "cooldown": christmas.COOLDOWN_SECONDS,
        })

    app.router.add_get("/christmas", christmas_page)
    app.router.add_get("/christmas/ws", christmas_ws)
    app.router.add_post("/christmas/command", christmas_command)
    app.router.add_get("/christmas/enabled", christmas_enabled)
    app.router.add_get("/christmas/status", christmas_status)

    srv._tick_task = asyncio.create_task(srv._tick_loop())

    if not BOSS_SECRET:
        print("⚠️ BOSS_SECRET is not set - shop gear is DISABLED. Set it with: fly secrets set BOSS_SECRET=...")

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, HOST, PORT)
    await site.start()
    print(f"🚀 Boss Battle running on http://{HOST}:{PORT}")
    print(f"🎄 Christmas tree at http://{HOST}:{PORT}/christmas")

    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main_async())