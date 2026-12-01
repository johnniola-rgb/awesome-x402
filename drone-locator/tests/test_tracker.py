import pytest

from dronelocator import djiwifi, remoteid as r
from dronelocator.geo import LocalFrame, haversine_m
from dronelocator.ingest import observation_from_dji, observation_from_remoteid
from dronelocator.models import EmitterReport, SensorFix
from dronelocator.tracker import Tracker

F = LocalFrame(39.75, -105.0)
SN = "1581F5FKD22940C0B1A7"


def ble(tr, msg, t, mac="E4:5F:01:AA:10:01"):
    sd = r.build_ble_service_data(msg)
    return tr.add_observation(observation_from_remoteid(r.parse_ble_service_data(sd), "ble", mac=mac, timestamp=t))


def test_separate_ble_messages_build_one_track_with_live_pilot(tmp_path):
    tr = Tracker(log_path=tmp_path / "log.jsonl")
    tr.add_sensor_fix(SensorFix("kit", 39.75, -105.0, 0))
    ble(tr, r.encode_basic_id(SN), 100)
    ble(tr, r.encode_location(*F.to_latlon(10, 10), 1650, 0.0, 0, 0, 0, status=1), 100)
    ble(tr, r.encode_location(*F.to_latlon(50, 300), 1710, 60.0, 8, 0, 0, status=2), 110)
    ble(tr, r.encode_system(*F.to_latlon(0, 0), 1), 110)
    assert len(tr.tracks) == 1
    t = next(iter(tr.tracks.values()))
    assert t.uas_id == SN and t.identity.manufacturer == "DJI"
    assert t.home.kind in ("take-off (observed)", "take-off (inferred)")
    assert haversine_m(t.home.lat, t.home.lon, *F.to_latlon(10, 10)) < 1
    p = tr.pilot_estimate(t, now=111)
    assert p["method"] == "broadcast" and haversine_m(p["lat"], p["lon"], 39.75, -105.0) < 1
    snap = tr.snapshot(now=111)
    assert snap["tracks"][0]["range_m"] == pytest.approx(304, abs=2)
    assert (tmp_path / "log.jsonl").read_text().count('"kind": "obs"') == 4


def test_takeoff_type_operator_location_becomes_home():
    tr = Tracker()
    pack = r.encode_pack([r.encode_basic_id("1596A3G7H2K9XQ1", 1, 1), r.encode_location(39.76, -105.0, 1700, 90),
                          r.encode_system(39.751, -105.001, 0)])
    t = tr.add_observation(observation_from_remoteid(r.decode_pack(pack), "wifi-nan", mac="02:00:00:00:00:01", timestamp=5))
    assert t.home.kind == "take-off (Remote ID)"
    assert t.operator is None
    assert tr.pilot_estimate(t, now=6)["method"] == "takeoff"
    assert t.identity.broadcast_module


def test_dji_droneid_merges_with_remote_id_track():
    tr = Tracker()
    fc = "37QDK7G0021XYZ"
    ble(tr, r.encode_basic_id("1581F" + fc + "0"), 10)
    rec = djiwifi.parse_vendor_ie(djiwifi.build_vendor_ie(fc, 39.751, -105.0, 39.75, -105.0, 70))
    tr.add_observation(observation_from_dji(rec, "dji-wifi", mac="60:60:1F:12:34:56", timestamp=11))
    assert len(tr.tracks) == 1
    t = next(iter(tr.tracks.values()))
    assert {"ble", "dji-wifi"} <= t.sources
    assert t.home.kind == "home point" and t.identity.model == "Mini SE"


def test_pilot_moved_alert_and_rf_fallback():
    tr = Tracker()
    ble(tr, r.encode_basic_id(SN), 0)
    for i, e in enumerate(range(0, 80, 10)):
        ble(tr, r.encode_system(*F.to_latlon(e, 0), 1), float(i * 5))
    tr.tick(now=40.0)
    assert any("pilot moved" in a["msg"] for a in tr.alerts)
    t = next(iter(tr.tracks.values()))
    # operator broadcast goes stale -> RF fix linked by track_hint takes over
    for sid, p in {"a": (-400, 300), "b": (450, 250)}.items():
        lat, lon = F.to_latlon(*p)
        import math
        b = (math.degrees(math.atan2(70 - p[0], 0 - p[1])) + 360) % 360
        tr.add_emitter_report(EmitterReport("bearing", "ctl", sid, lat, lon, 100.0, bearing_deg=b,
                                            track_hint="E4:5F:01:AA:10:01"))
    tr.tick(now=101.0)
    est = tr.pilot_estimate(t, now=101.0)
    assert est["method"] == "rf"
    assert haversine_m(est["lat"], est["lon"], *F.to_latlon(70, 0)) < 2


def test_spoofed_operator_position_flagged():
    import math
    tr = Tracker()
    ble(tr, r.encode_basic_id(SN), 100)
    ble(tr, r.encode_system(*F.to_latlon(2000, 2000), 1), 100)   # claims 2.8 km away
    for sid, p in {"a": (-400, 300), "b": (450, 250), "c": (0, -450)}.items():
        lat, lon = F.to_latlon(*p)
        b = (math.degrees(math.atan2(0 - p[0], 0 - p[1])) + 360) % 360
        tr.add_emitter_report(EmitterReport("bearing", "ctl", sid, lat, lon, 100.0, bearing_deg=b, track_hint=SN))
    tr.tick(now=101.0)
    assert any("spoofed" in a["msg"] for a in tr.alerts)


def test_emergency_and_geofence_alerts():
    tr = Tracker(geofence_m=200)
    tr.add_sensor_fix(SensorFix("kit", 39.75, -105.0, 0))
    ble(tr, r.encode_basic_id(SN), 1)
    ble(tr, r.encode_location(*F.to_latlon(50, 50), 1700, 40, status=3), 2)
    tr.tick(now=3)
    msgs = " | ".join(a["msg"] for a in tr.alerts)
    assert "EMERGENCY" in msgs and "within" in msgs


def test_exports():
    tr = Tracker()
    ble(tr, r.encode_basic_id(SN), 1)
    ble(tr, r.encode_location(39.751, -105.0, 1700, 0, status=1), 2)
    ble(tr, r.encode_location(39.752, -105.0, 1700, 30, status=2), 3)
    ble(tr, r.encode_system(39.7505, -105.0, 1), 3)
    tid = next(iter(tr.tracks))
    gj = tr.export_geojson(tid)
    names = [f["properties"]["name"] for f in gj["features"]]
    assert "drone path" in names and "pilot estimate" in names
    assert "<kml" in tr.export_kml(tid) and tr.export_kml("nope") is None
