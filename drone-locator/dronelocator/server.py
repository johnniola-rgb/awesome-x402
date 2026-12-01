"""Web server: serves the tablet UI and pushes a fresh picture every refresh
over a WebSocket. Any browser works (Android, iPad, Windows tablet), so the
radios can live in the case on a small Linux computer and the tablet just
connects to it over the case's Wi-Fi hotspot or USB tethering."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from pathlib import Path
from typing import Optional

from aiohttp import WSMsgType, web

from .ingest import parse_json_message
from .models import EmitterReport, Observation, SensorFix
from .sources import Source
from .tracker import Tracker

log = logging.getLogger(__name__)
STATIC = Path(__file__).with_name("web") / "static"
TASKS = web.AppKey("tasks", list)


class App:
    def __init__(self, tracker: Tracker, sources: list[Source], refresh_s: float = 1.0,
                 token: Optional[str] = None, tiles_dir: Optional[Path] = None):
        self.tracker = tracker
        self.sources = sources
        self.refresh_s = refresh_s
        self.token = token
        self.tiles_dir = tiles_dir
        self.clients: set[web.WebSocketResponse] = set()
        self.started = time.time()
        self.source_errors: dict[str, str] = {}

    # ------------------------------------------------------------ data input
    def emit(self, item) -> None:
        try:
            if isinstance(item, Observation):
                self.tracker.add_observation(item)
            elif isinstance(item, EmitterReport):
                self.tracker.add_emitter_report(item)
            elif isinstance(item, SensorFix):
                self.tracker.add_sensor_fix(item)
        except Exception:
            log.exception("failed to ingest %r", item)

    async def _run_source(self, src: Source) -> None:
        while True:
            try:
                await src.run(self.emit)
                return  # finished (e.g. pcap replay)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.source_errors[src.name] = f"{type(e).__name__}: {e}"
                log.error("source %s failed: %s – restarting in 5 s", src.name, e)
                await asyncio.sleep(5)

    async def _refresh_loop(self) -> None:
        while True:
            try:
                self.tracker.tick()
                if self.clients:
                    payload = json.dumps(self.state(), default=str)
                    await asyncio.gather(*(self._send(ws, payload) for ws in list(self.clients)))
            except Exception:
                log.exception("refresh failed")
            await asyncio.sleep(self.refresh_s)

    async def _send(self, ws: web.WebSocketResponse, payload: str) -> None:
        try:
            await ws.send_str(payload)
        except (ConnectionError, RuntimeError):
            self.clients.discard(ws)

    def state(self) -> dict:
        snap = self.tracker.snapshot()
        snap["sources"] = [{**s.status(), "error": self.source_errors.get(s.name)} for s in self.sources]
        snap["uptime_s"] = round(time.time() - self.started)
        snap["refresh_s"] = self.refresh_s
        return snap

    # ---------------------------------------------------------------- routes
    @web.middleware
    async def auth(self, request: web.Request, handler):
        if self.token and not request.path.startswith("/vendor/"):
            supplied = (request.query.get("token") or request.headers.get("X-Token")
                        or request.cookies.get("dl_token") or "")
            if not hmac.compare_digest(supplied, self.token):
                return web.Response(status=401, text="Unauthorized: open the URL printed at start-up "
                                                     "(it includes ?token=...)")
        resp = await handler(request)
        if self.token and request.query.get("token") and isinstance(resp, web.StreamResponse) \
                and not isinstance(resp, web.WebSocketResponse):
            resp.set_cookie("dl_token", self.token, httponly=True, samesite="Strict")
        return resp

    async def index(self, request: web.Request) -> web.StreamResponse:
        return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

    async def api_state(self, request: web.Request) -> web.Response:
        return web.json_response(self.state(), dumps=lambda o: json.dumps(o, default=str))

    async def ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        self.clients.add(ws)
        await self._send(ws, json.dumps(self.state(), default=str))
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        await self._handle_ui_message(json.loads(msg.data))
                    except (ValueError, KeyError, TypeError) as e:
                        await ws.send_str(json.dumps({"error": str(e)}))
        finally:
            self.clients.discard(ws)
        return ws

    async def _handle_ui_message(self, msg: dict) -> None:
        """Messages from the tablet: its GPS fix and manual bearings."""
        kind = msg.get("type")
        if kind == "tablet_position":
            self.emit(SensorFix(msg.get("sensor_id", "tablet"), float(msg["lat"]), float(msg["lon"]),
                                time.time(), msg.get("accuracy_m"), msg.get("heading_deg"), source="tablet"))
        elif kind == "manual_bearing":
            lat, lon = msg.get("lat"), msg.get("lon")
            if lat is None or lon is None:
                # The person taking the bearing may have walked away from the case:
                # a fresh tablet GPS fix beats the case's own position.
                tab = self.tracker.sensors.get("tablet")
                pos = tab if tab and time.time() - tab.timestamp < 30 else self.tracker.kit_position()
                if pos is None:
                    raise ValueError("no position for this bearing – enable GPS or enter coordinates")
                lat, lon = pos.lat, pos.lon
            self.emit(EmitterReport("bearing", str(msg.get("emitter_id") or "manual-1"), "operator-manual",
                                    float(lat), float(lon), time.time(), bearing_deg=float(msg["bearing_deg"]) % 360,
                                    sigma_deg=float(msg.get("sigma_deg", 10)), label=msg.get("label"),
                                    track_hint=msg.get("track_hint")))
        elif kind == "clear_emitter":
            self.tracker.emitters.pop(str(msg["emitter_id"]), None)

    async def api_ingest(self, request: web.Request) -> web.Response:
        body = await request.text()
        n = 0
        for line in body.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                for it in parse_json_message(json.loads(line), default_sensor=f"http:{request.remote}"):
                    self.emit(it)
                    n += 1
            except ValueError:
                return web.json_response({"error": "invalid JSON"}, status=400)
        return web.json_response({"accepted": n})

    async def api_bearing(self, request: web.Request) -> web.Response:
        try:
            await self._handle_ui_message({"type": "manual_bearing", **(await request.json())})
        except (ValueError, KeyError, TypeError) as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"ok": True})

    async def export(self, request: web.Request) -> web.Response:
        tid, fmt = request.match_info["tid"], request.match_info["fmt"]
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in tid)
        if fmt == "kml":
            kml = self.tracker.export_kml(tid)
            if kml is None:
                raise web.HTTPNotFound()
            return web.Response(text=kml, content_type="application/vnd.google-earth.kml+xml",
                                headers={"Content-Disposition": f'attachment; filename="{safe}.kml"'})
        gj = self.tracker.export_geojson(tid)
        if gj is None:
            raise web.HTTPNotFound()
        return web.json_response(gj, headers={"Content-Disposition": f'attachment; filename="{safe}.geojson"'})

    async def tile(self, request: web.Request) -> web.StreamResponse:
        if not self.tiles_dir:
            raise web.HTTPNotFound()
        z, x, y = (request.match_info[k] for k in ("z", "x", "y"))
        if not (z.isdigit() and x.isdigit() and y.isdigit()):
            raise web.HTTPBadRequest()
        for ext in ("png", "jpg", "webp"):
            p = self.tiles_dir / z / x / f"{y}.{ext}"
            if p.is_file():
                return web.FileResponse(p)
        raise web.HTTPNotFound()

    async def config(self, request: web.Request) -> web.Response:
        return web.json_response({"offline_tiles": bool(self.tiles_dir), "refresh_s": self.refresh_s})

    def build(self) -> web.Application:
        app = web.Application(middlewares=[self.auth], client_max_size=1 << 20)
        app.router.add_get("/", self.index)
        app.router.add_get("/ws", self.ws)
        app.router.add_get("/api/state", self.api_state)
        app.router.add_get("/api/config", self.config)
        app.router.add_post("/api/ingest", self.api_ingest)
        app.router.add_post("/api/bearing", self.api_bearing)
        app.router.add_get(r"/api/export/{tid}.{fmt:(kml|geojson)}", self.export)
        app.router.add_get(r"/tiles/{z}/{x}/{y}.png", self.tile)
        app.router.add_static("/static/", STATIC, show_index=False)
        app.router.add_static("/vendor/", STATIC / "vendor", show_index=False)

        async def startup(app: web.Application) -> None:
            app[TASKS] = [asyncio.create_task(self._run_source(s)) for s in self.sources]
            app[TASKS].append(asyncio.create_task(self._refresh_loop()))

        async def cleanup(app: web.Application) -> None:
            for t in app[TASKS]:
                t.cancel()
            await asyncio.gather(*app[TASKS], return_exceptions=True)
            for ws in list(self.clients):
                await ws.close()
            self.tracker.close()

        app.on_startup.append(startup)
        app.on_cleanup.append(cleanup)
        return app
