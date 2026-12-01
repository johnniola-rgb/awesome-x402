import asyncio
import json

import pytest

from dronelocator.geo import haversine_m
from dronelocator.server import App
from dronelocator.sources.simulator import SERIAL_A, SimulatorSource
from dronelocator.tracker import Tracker

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402


def run_sim(seconds, tracker, sim=None, t0=1_000_000.0):
    sim = sim or SimulatorSource()
    for k in range(seconds):
        now = t0 + k
        sim.step(float(k), now, lambda it: (tracker.add_observation(it) if type(it).__name__ == "Observation" else
                                            tracker.add_emitter_report(it) if type(it).__name__ == "EmitterReport" else
                                            tracker.add_sensor_fix(it)))
        tracker.tick(now)
    return sim, t0 + seconds - 1


def test_simulated_scenario_end_to_end():
    tr = Tracker()
    sim, now = run_sim(280, tr)
    snap = tr.snapshot(now)
    by = {t["uas_id"] or t["dji_serial"]: t for t in snap["tracks"]}
    assert len(snap["tracks"]) == 3       # A, B, D broadcast; C is RF only

    a = by[SERIAL_A]
    assert a["identity"]["manufacturer"] == "DJI"
    assert a["pilot"]["method"] == "broadcast"
    truth = sim.ll(*sim.pilot_a(279))
    assert haversine_m(a["pilot"]["lat"], a["pilot"]["lon"], *truth) < 2
    assert a["home"] is not None
    assert any("pilot moved" in al["msg"] for al in snap["alerts"])

    b = by["37QDK7G0021XYZ"]
    assert b["identity"]["model"] == "Mini SE" and b["home"]["kind"] == "home point"
    assert b["pilot"]["method"] == "takeoff"

    em, = snap["emitters"]
    truth_c = sim.ll(*sim.pilot_c(279))
    assert haversine_m(em["fix"]["lat"], em["fix"]["lon"], *truth_c) < 60   # follows the moving pilot
    start_c = sim.ll(*sim.pilot_c(0))
    assert haversine_m(em["history"][0][0], em["history"][0][1], *start_c) < 60


def test_http_api_auth_ingest_export():
    async def go():
        app = App(Tracker(), [], refresh_s=0.05, token="s3cret")
        async with TestClient(TestServer(app.build())) as c:
            assert (await c.get("/api/state")).status == 401
            r = await c.get("/?token=s3cret")
            assert r.status == 200 and "Drone Locator" in await r.text()
            # cookie now set
            line = json.dumps({"serial_number": "1581F5FKD22940C0B1A7", "lat": 39.75, "lon": -105.0,
                               "operator_lat": 39.749, "operator_lon": -105.001})
            r = await c.post("/api/ingest", data=line)
            assert (await r.json())["accepted"] == 1
            r = await c.post("/api/bearing", json={"bearing_deg": 10})
            assert r.status == 400   # no kit position yet
            st = await (await c.get("/api/state")).json()
            tid = st["tracks"][0]["id"]
            assert st["tracks"][0]["pilot"]["method"] == "broadcast"
            r = await c.get(f"/api/export/{tid}.kml")
            assert r.status == 200 and "<kml" in await r.text()
            ws = await c.ws_connect("/ws")
            first = json.loads((await ws.receive()).data)
            assert first["tracks"]
            await ws.send_str(json.dumps({"type": "tablet_position", "lat": 39.75, "lon": -105.0}))
            await ws.send_str(json.dumps({"type": "manual_bearing", "bearing_deg": 90, "emitter_id": "m1"}))
            for _ in range(20):
                d = json.loads((await ws.receive()).data)
                if d.get("emitters"):
                    break
            assert d["kit"]["source"] == "tablet" and d["emitters"][0]["id"] == "m1"
            await ws.close()
    asyncio.run(go())


def test_static_assets_served():
    async def go():
        async with TestClient(TestServer(App(Tracker(), []).build())) as c:
            for p in ("/static/app.js", "/static/style.css", "/vendor/leaflet/leaflet.js"):
                assert (await c.get(p)).status == 200, p
    asyncio.run(go())


def test_manual_bearing_uses_fresh_tablet_position():
    import time
    from dronelocator.models import SensorFix

    async def go():
        app = App(Tracker(), [])
        app.tracker.add_sensor_fix(SensorFix("kit", 39.75, -105.0, time.time()))
        app.tracker.add_sensor_fix(SensorFix("tablet", 39.752, -105.003, time.time()))
        await app._handle_ui_message({"type": "manual_bearing", "bearing_deg": 45, "emitter_id": "x"})
        r = app.tracker.emitters["x"].reports[-1]
        assert (r.sensor_lat, r.sensor_lon) == (39.752, -105.003)
        app.tracker.sensors["tablet"].timestamp -= 120          # stale tablet fix -> kit
        await app._handle_ui_message({"type": "manual_bearing", "bearing_deg": 45, "emitter_id": "x"})
        assert app.tracker.emitters["x"].reports[-1].sensor_lat == 39.75
    asyncio.run(go())
