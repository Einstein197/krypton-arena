import asyncio
import os
import time
from aiohttp import web

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HOST = "0.0.0.0"
PORT = int(os.getenv("CHRISTMAS_PORT", "8081"))

COOLDOWN_SECONDS = 300
TOTAL_LIGHTS = 24

lights = [False] * TOTAL_LIGHTS
lit_by = {}
last_by_user = {}
ws_clients = set()
events = []
event_id = 0
lock = asyncio.Lock()


def add_event(text, color="#ffd166"):
    global event_id
    event_id += 1
    events.append({"id": event_id, "text": text, "color": color})
    del events[:-15]


def payload():
    return {
        "lights": lights,
        "lit_count": sum(lights),
        "total": TOTAL_LIGHTS,
        "lit_by": lit_by,
        "events": events[-10:],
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


async def command_handler(request):
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "bad request"}, status=400)

    user = data.get("user")
    cmd = data.get("cmd")
    if not user or cmd != "light":
        return web.json_response({"ok": False, "error": "bad request"}, status=400)

    async with lock:
        now = time.monotonic()
        last = last_by_user.get(user, float("-inf"))
        remaining = COOLDOWN_SECONDS - (now - last)
        if remaining > 0:
            return web.json_response({
                "ok": False,
                "error": "cooldown",
                "retry_after": int(remaining) + 1,
            })

        unlit = [i for i, v in enumerate(lights) if not v]
        if not unlit:
            return web.json_response({"ok": False, "error": "all lit"})

        idx = unlit[0]
        lights[idx] = True
        lit_by[str(idx)] = user
        last_by_user[user] = now
        add_event(f"🎄 {user} lit a light! ({sum(lights)}/{TOTAL_LIGHTS})", "#ffd166")

    await broadcast()
    return web.json_response({
        "ok": True,
        "lit": sum(lights),
        "total": TOTAL_LIGHTS,
    })


async def status_handler(request):
    return web.json_response({
        "ok": True,
        "lit": sum(lights),
        "total": TOTAL_LIGHTS,
        "cooldown": COOLDOWN_SECONDS,
    })


async def christmas_page_handler(request):
    path = os.path.join(BASE_DIR, "christmas.html")
    if not os.path.exists(path):
        return web.Response(text="christmas.html not found", status=404)
    return web.FileResponse(path, headers={"Cache-Control": "no-cache"})


async def enabled_handler(request):
    return web.json_response({"enabled": os.getenv("CHRISTMAS_ENABLED", "1") != "0"})


def create_app():
    app = web.Application()
    app.router.add_get("/", christmas_page_handler)
    app.router.add_get("/ws", ws_handler)
    app.router.add_post("/command", command_handler)
    app.router.add_get("/status", status_handler)
    app.router.add_get("/enabled", enabled_handler)
    return app


async def main_async():
    app = create_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, HOST, PORT)
    await site.start()
    print(f"🎄 Christmas server running on http://{HOST}:{PORT}")
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main_async())