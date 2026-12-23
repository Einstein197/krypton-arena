import asyncio
import os
import random
import socket
import time
import urllib.request
import webbrowser

import aiohttp
from aiohttp import web
from twitchio.ext import commands
from twitchdatabase import add_points
try:
    from twitchdatabase import init_db
except ImportError:
    init_db = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

ENV_LOADED = []


def _load_env_file(path):
    """Minimal .env reader: KEY=value lines, doesn't override real env vars."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.lower().startswith("export "):
                    line = line[7:]
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
        ENV_LOADED.append(path)
    except OSError:
        pass


for _d in (BASE_DIR, os.path.dirname(BASE_DIR), os.getcwd()):
    for _name in (".env", "env"):
        _f = os.path.join(_d, _name)
        if os.path.isfile(_f):
            _load_env_file(_f)

HOST = os.getenv("ARENA_HOST", "0.0.0.0")
PORT = int(os.getenv("ARENA_PORT", "25002"))

ARENA_WIN_REWARD = 20
ROUND_SECONDS = 90
AUTO_RESET_SECONDS = 1800      # 30 minutes wait after a winner before auto-reset
MIN_PLAYERS = 5               # need this many players before fight starts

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


# ==========================================================
# GAME SERVER
# ==========================================================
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
        self.runner = None
        self._hazard_task = None
        self._tick_task = None
        self._reset_task = None

    # ---------- helpers ----------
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
            print("⏰ Auto-resetting arena after 30 mins.")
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

    # ---------- websocket ----------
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

    # ---------- commands ----------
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
            # Start the fight ONLY when MIN_PLAYERS (10) have joined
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

    # ---------- background loops ----------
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

    # ---------- misc web handlers ----------
    async def index_handler(self, request):
        path = os.path.join(BASE_DIR, "arena.html")
        if not os.path.exists(path):
            return web.Response(text=f"arena.html not found in {BASE_DIR}", status=404)
        return web.FileResponse(path)

    async def version_handler(self, request):
        path = os.path.join(BASE_DIR, "arena.html")
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0
        return web.json_response({"v": mtime})

    async def debug_handler(self, request):
        path = os.path.join(BASE_DIR, "arena.html")
        return web.json_response({
            "base_dir": BASE_DIR,
            "html_path": path,
            "html_exists": os.path.exists(path),
            "html_size": os.path.getsize(path) if os.path.exists(path) else -1,
            "host": HOST,
            "port": PORT,
            "min_players": MIN_PLAYERS,
            "auto_reset_seconds": AUTO_RESET_SECONDS,
        })

    def _add_routes(self):
        r = self.app.router
        r.add_get("/", self.index_handler)
        r.add_get("/ws", self.ws_handler)
        r.add_post("/command", self.command_handler)
        r.add_get("/version", self.version_handler)
        r.add_get("/debug", self.debug_handler)

    async def start(self):
        self._add_routes()
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        await web.TCPSite(self.runner, HOST, PORT).start()
        self._hazard_task = asyncio.create_task(self._hazard_loop())
        self._tick_task = asyncio.create_task(self._tick_loop())
        print(f"🚀 Arena server started at http://{HOST}:{PORT}")

    async def stop(self):
        for t in (self._reset_task, self._hazard_task, self._tick_task):
            if t:
                t.cancel()
        if self.runner:
            await self.runner.cleanup()


# ==========================================================
# TWITCH COMMANDS (twitchio 2.x Cog)
# ==========================================================
class ArenaCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.session = None
        self._poll_task = None
        self._paid_round = None

    async def _arena_cmd(self, user, cmd):
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession()
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._win_poller())
        try:
            async with self.session.post(
                f"http://127.0.0.1:{PORT}/command",
                json={"user": user, "cmd": cmd},
                timeout=aiohttp.ClientTimeout(total=5),
            ) as r:
                return await r.json()
        except Exception:
            return {"ok": False, "error": "server offline"}

    async def _resolve_twitch_user(self, name):
        try:
            users = await self.bot.fetch_users(names=[name.lower()])
            if users:
                return users[0].id, users[0].name
        except Exception as e:
            print(f"resolve user failed for {name}: {e}")
        return None

    async def _say(self, text):
        for ch in self.bot.connected_channels:
            await ch.send(text)

    async def _win_poller(self):
        while True:
            await asyncio.sleep(3)
            res = await self._arena_cmd("system", "status")
            if not res.get("ok") or res.get("status") != "finished":
                continue
            rnd = res.get("round")
            if self._paid_round is None:
                self._paid_round = rnd
                continue
            if rnd == self._paid_round:
                continue
            self._paid_round = rnd
            winner = res.get("winner")
            if not winner or winner == "No one":
                await self._say("💀 The round ended with no winner!")
                continue
            resolved = await self._resolve_twitch_user(winner)
            if resolved:
                wid, wname = resolved
                add_points(wid, wname, ARENA_WIN_REWARD)
                await self._say(f"🏆 @{winner} wins the Krypton Arena and {ARENA_WIN_REWARD} kryptonites!")
            else:
                await self._say(f"🏆 @{winner} wins the Krypton Arena!")

    async def _err(self, ctx, res):
        err = res.get("error", "")
        name = ctx.author.name
        if err == "cooldown":
            await ctx.send(f"⏳ @{name}, that ability is on cooldown!")
        elif err == "not active":
            await ctx.send(f"⏳ @{name}, the fight hasn't started yet! Need {MIN_PLAYERS} players ({len(res.get('players', []))} joined).")
        elif err == "not in arena":
            await ctx.send(f"❗ @{name}, type !join first!")
        elif err == "dead":
            await ctx.send(f"💀 @{name}, you're dead. Wait for the next round!")
        elif err == "no targets":
            await ctx.send(f"😶 @{name}, there's nobody to hit!")
        elif err == "server offline":
            await ctx.send("❌ Arena server is offline.")

    async def _handle_action(self, ctx, res, verb):
        if res.get("ok"):
            await ctx.send(f"💥 @{ctx.author.name} {verb} @{res['target']} for {res['damage']} damage!")
        else:
            await self._err(ctx, res)

    @commands.command(name="join")
    async def arena_join(self, ctx: commands.Context):
        res = await self._arena_cmd(ctx.author.name, "join")
        if res.get("ok"):
            cls = res.get("class", "fighter")
            await ctx.send(f"⚔️ @{ctx.author.name} joined the arena as {cls.upper()}!")
        elif res.get("error") == "already joined":
            await ctx.send(f"😅 @{ctx.author.name}, you're already in the arena!")
        elif res.get("error") == "round finished":
            await ctx.send(f"⏳ @{ctx.author.name}, round is over — wait for the auto-reset!")
        else:
            await self._err(ctx, res)

    @commands.command(name="attack", aliases=["hit"])
    async def arena_attack(self, ctx: commands.Context):
        await self._handle_action(ctx, await self._arena_cmd(ctx.author.name, "attack"), "attacked")

    @commands.command(name="smash")
    async def arena_smash(self, ctx: commands.Context):
        await self._handle_action(ctx, await self._arena_cmd(ctx.author.name, "smash"), "smashed")

    @commands.command(name="heal")
    async def arena_heal(self, ctx: commands.Context):
        res = await self._arena_cmd(ctx.author.name, "heal")
        if res.get("ok"):
            await ctx.send(f"💚 @{ctx.author.name} healed for {res['healed']}!")
        else:
            await self._err(ctx, res)

    @commands.command(name="shield")
    async def arena_shield(self, ctx: commands.Context):
        res = await self._arena_cmd(ctx.author.name, "shield")
        if res.get("ok"):
            await ctx.send(f"🛡️ @{ctx.author.name} raised a shield!")
        else:
            await self._err(ctx, res)

    @commands.command(name="poison")
    async def arena_poison(self, ctx: commands.Context):
        res = await self._arena_cmd(ctx.author.name, "poison")
        if res.get("ok"):
            await ctx.send(f"☠️ @{ctx.author.name} poisoned @{res['target']}!")
        else:
            await self._err(ctx, res)

    @commands.command(name="dash")
    async def arena_dash(self, ctx: commands.Context):
        res = await self._arena_cmd(ctx.author.name, "dash")
        if res.get("ok"):
            await ctx.send(f"💨 @{ctx.author.name} dashed!")
        else:
            await self._err(ctx, res)

    @commands.command(name="areset")
    async def arena_reset(self, ctx: commands.Context):
        is_mod = ctx.author.is_mod or ctx.author.name.lower() == self.bot.nick.lower()
        if not is_mod:
            return
        await self._arena_cmd("system", "reset")
        await ctx.send("🔄 Arena reset! Type !join to play.")

    @commands.command(name="astatus")
    async def arena_status(self, ctx: commands.Context):
        res = await self._arena_cmd("system", "status")
        if not res.get("ok"):
            await self._err(ctx, res)
            return
        players = res.get("players", [])
        if not players:
            await ctx.send("🕒 Arena is empty. Type !join to start!")
        else:
            await ctx.send(f"🕒 {res['status']} | {len(players)} players: {', '.join(players)}")


def prepare(bot):
    bot.add_cog(ArenaCog(bot))


# ==========================================================
# STANDALONE ARENA BOT
# ==========================================================
class ArenaBot(commands.Bot):
    def __init__(self, token, channel, client_id=None):
        kwargs = {"client_id": client_id} if client_id else {}
        super().__init__(token=token, prefix="!", initial_channels=[channel], **kwargs)
        self.srv = ArenaServer()
        self.loop.create_task(self._start_server())
        self.add_cog(ArenaCog(self))

    async def _start_server(self):
        try:
            await self.srv.start()
        except OSError as e:
            print(f"\n❌ Can't start the arena web server on port {PORT}: {e}")
            print("   Something else is already using that port (an old arena window?).")
            print(f"   Find it:  netstat -ano | findstr :{PORT}   then  taskkill /PID <id> /F")
            print("   Or set ARENA_PORT=25003 in your .env\n")
            await self.close()

    async def event_ready(self):
        print(f"✅ Arena bot connected to Twitch as {self.nick}")

    async def event_command_error(self, ctx, error):
        if isinstance(error, commands.CommandNotFound):
            return
        print(f"command error in !{getattr(ctx.command, 'name', '?')}: {error!r}")


# ==========================================================
# APP / ENTRYPOINT
# ==========================================================
def get_local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = "127.0.0.1"
    finally:
        s.close()
    return ip


def get_public_ip():
    try:
        with urllib.request.urlopen("https://api.ipify.org", timeout=3) as r:
            return r.read().decode().strip()
    except Exception:
        return "unavailable"


def create_app():
    srv = ArenaServer()
    app = srv.app
    app["srv"] = srv
    srv._add_routes()

    async def _on_startup(app):
        srv._hazard_task = asyncio.create_task(srv._hazard_loop())
        srv._tick_task = asyncio.create_task(srv._tick_loop())

    async def _on_cleanup(app):
        for t in (srv._hazard_task, srv._tick_task, srv._reset_task):
            if t:
                t.cancel()

    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)
    return app


def main():
    local_ip = get_local_ip()
    url = f"http://127.0.0.1:{PORT}"

    print(f"🚀 Arena on {HOST}:{PORT}")
    print(f"   🏠  Localhost:  {url}")
    print(f"   🖥️  LAN:        http://{local_ip}:{PORT}")
    print(f"   📁  Serving:    {os.path.join(BASE_DIR, 'arena.html')}")
    print(f"   ⚔️  Min players: {MIN_PLAYERS}")
    print(f"   ⏳  Auto-reset:  {AUTO_RESET_SECONDS // 60} min after winner")

    if init_db:
        try:
            init_db()
        except Exception as e:
            print(f"init_db failed (continuing): {e}")

    token = os.getenv("TWITCH_TOKEN") or os.getenv("ARENA_TWITCH_TOKEN")
    client_id = os.getenv("TWITCH_CLIENT_ID")
    channel = os.getenv("ARENA_TWITCH_CHANNEL") or os.getenv("TWITCH_CHANNEL") or "kryptonbot197"

    print(f"   📄  .env loaded: {ENV_LOADED if ENV_LOADED else 'NONE FOUND'}")
    print(f"   🔑  TWITCH_TOKEN: {'found' if token else 'MISSING'} | channel: {channel}")
    webbrowser.open(url)
    if token and channel:
        ArenaBot(token, channel.lstrip("#").lower(), client_id).run()
    else:
        print("⚠️  TWITCH_TOKEN not set -> web server only, no Twitch chat.")
        try:
            web.run_app(create_app(), host=HOST, port=PORT)
        except OSError as e:
            print(f"\n❌ Can't start on port {PORT}: {e}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:
        import traceback
        traceback.print_exc()
        input("\n❌ Arena crashed (error above). Press Enter to close...")