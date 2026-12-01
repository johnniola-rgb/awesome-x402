"""Fuse all observations into tracks: one per drone, each with its take-off
(home) point, its pilot's current best-estimate position, the pilot's trail,
and an identity.

Pilot position, in order of preference:

1. Remote ID System message with operator location type ``live`` or
   ``fixed`` – the ground station's own GPS, updated as the pilot moves.
2. DJI DroneID v2 pilot-app GPS position.
3. RF triangulation of the controller (no broadcast needed).
4. Take-off point (Remote ID ``takeoff`` type, DJI home point, or inferred
   from the first ground-level sighting). Most pilots stand near where they
   launched, so this is the last-resort estimate and is labelled as such.

When both a broadcast position and an RF fix exist they are compared: a
large disagreement is flagged, because broadcast data can be spoofed.
"""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .geo import bearing_deg, haversine_m, valid_latlon
from .identify import Identifier, Identity
from .models import EmitterReport, Observation, SensorFix
from .triangulate import Emitter

log = logging.getLogger(__name__)

ACTIVE_S = 30.0            # a track with nothing newer than this is "lost"
PRUNE_S = 3600.0           # forget lost tracks after an hour (they remain in the log file)
OPERATOR_FRESH_S = 30.0
PILOT_MOVE_ALERT_M = 30.0
SPOOF_DISAGREE_M = 300.0


@dataclass
class Point:
    lat: float
    lon: float
    t: float
    alt: Optional[float] = None
    kind: Optional[str] = None
    source: Optional[str] = None
    accuracy_m: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v is not None}


@dataclass
class Track:
    id: str
    first_seen: float
    last_seen: float
    keys: set[str] = field(default_factory=set)
    macs: set[str] = field(default_factory=set)
    ssids: set[str] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)
    sensors: set[str] = field(default_factory=set)
    uas_id: Optional[str] = None
    id_type: Optional[str] = None
    dji_serial: Optional[str] = None
    ua_type: Optional[str] = None
    operator_id: Optional[str] = None
    self_id: Optional[str] = None
    product_type: Optional[int] = None
    product_name: Optional[str] = None
    rssi: Optional[float] = None
    state: dict[str, Any] = field(default_factory=dict)
    trail: deque = field(default_factory=lambda: deque(maxlen=3000))
    operator: Optional[Point] = None
    operator_trail: deque = field(default_factory=lambda: deque(maxlen=3000))
    home: Optional[Point] = None
    takeoff_time: Optional[float] = None
    identity: Identity = field(default_factory=Identity)
    last_status: Optional[str] = None
    move_alerted_at: float = float("-inf")
    last_ground: Optional[Point] = None
    spoof_alerted: bool = False


class Tracker:
    def __init__(self, identifier: Optional[Identifier] = None, log_path: Optional[Path] = None,
                 geofence_m: float = 500.0, window_s: float = 120.0, tau_s: float = 40.0):
        self.identifier = identifier or Identifier()
        self.tracks: dict[str, Track] = {}
        self.index: dict[str, str] = {}        # key (mac / serial) -> track id
        self.emitters: dict[str, Emitter] = {}
        self.sensors: dict[str, SensorFix] = {}
        self.alerts: deque[dict[str, Any]] = deque(maxlen=300)
        self.geofence_m = geofence_m
        self.window_s = window_s
        self.tau_s = tau_s
        self._alert_seq = 0
        self._new_track = False
        self._log = open(log_path, "a", buffering=1) if log_path else None
        self.counters = {"observations": 0, "emitter_reports": 0, "sensor_fixes": 0}

    # ------------------------------------------------------------------ input

    def _record(self, kind: str, payload: dict[str, Any]) -> None:
        if self._log:
            self._log.write(json.dumps({"kind": kind, **payload}, default=str) + "\n")

    def alert(self, level: str, msg: str, track_id: Optional[str] = None) -> None:
        self._alert_seq += 1
        a = {"id": self._alert_seq, "t": time.time(), "level": level, "msg": msg, "track": track_id}
        self.alerts.append(a)
        self._record("alert", a)
        log.info("ALERT [%s] %s", level, msg)

    def add_sensor_fix(self, fix: SensorFix) -> None:
        if not valid_latlon(fix.lat, fix.lon):
            return
        self.counters["sensor_fixes"] += 1
        self.sensors[fix.sensor_id] = fix
        self._record("sensor", fix.to_dict())

    def kit_position(self) -> Optional[SensorFix]:
        """Our own position: the 'kit' sensor if present, else the freshest fix."""
        if "kit" in self.sensors:
            return self.sensors["kit"]
        return max(self.sensors.values(), key=lambda s: s.timestamp, default=None)

    def add_emitter_report(self, r: EmitterReport) -> None:
        if not valid_latlon(r.sensor_lat, r.sensor_lon):
            return
        self.counters["emitter_reports"] += 1
        em = self.emitters.get(r.emitter_id)
        if em is None:
            em = self.emitters[r.emitter_id] = Emitter(r.emitter_id)
            self.alert("info", f"New RF emitter '{r.emitter_id}'" + (f" ({r.label})" if r.label else ""))
        em.add(r)
        self._record("emitter", r.to_dict())

    def _keys_for(self, obs: Observation) -> list[str]:
        keys = []
        if obs.uas_id:
            keys.append("id:" + obs.uas_id.upper())
        if obs.source.startswith("dji") and obs.extra.get("dji_serial"):
            sn = obs.extra["dji_serial"].upper()
            keys.append("dji:" + sn)
            # DJI's Remote ID serial is "1581F" + 14-digit FC serial + "0", or the
            # 20-character serial itself – lets a DroneID track merge with its Remote ID track.
            if sn.startswith("1581F"):
                keys.append("id:" + sn)
            elif len(sn) == 14:
                keys.append("id:1581F" + sn + "0")
        if obs.mac:
            keys.append("mac:" + obs.mac.upper())
        return keys

    def _find_or_create(self, obs: Observation) -> Track:
        keys = self._keys_for(obs)
        found = [self.index[k] for k in keys if k in self.index]
        found = list(dict.fromkeys(t for t in found if t in self.tracks))
        if found:
            tr = self.tracks[found[0]]
            for other_id in found[1:]:      # same aircraft seen via two links: merge
                self._merge(tr, self.tracks.pop(other_id))
        else:
            tid = keys[0] if keys else f"anon:{obs.sensor_id}:{obs.timestamp:.0f}"
            tr = Track(id=tid, first_seen=obs.timestamp, last_seen=obs.timestamp)
            self.tracks[tid] = tr
            self._new_track = True
        for k in keys:
            self.index[k] = tr.id
            tr.keys.add(k)
        return tr

    def _merge(self, into: Track, other: Track) -> None:
        for k in other.keys:
            self.index[k] = into.id
        into.keys |= other.keys
        into.macs |= other.macs
        into.ssids |= other.ssids
        into.sources |= other.sources
        into.sensors |= other.sensors
        into.first_seen = min(into.first_seen, other.first_seen)
        into.trail = deque(sorted([*into.trail, *other.trail], key=lambda p: p.t), maxlen=3000)
        into.operator_trail = deque(sorted([*into.operator_trail, *other.operator_trail], key=lambda p: p.t),
                                    maxlen=3000)
        for attr in ("uas_id", "id_type", "dji_serial", "ua_type", "operator_id", "self_id",
                     "product_type", "product_name", "home", "operator", "takeoff_time"):
            if getattr(into, attr) is None:
                setattr(into, attr, getattr(other, attr))

    def add_observation(self, obs: Observation) -> Optional[Track]:
        self.counters["observations"] += 1
        self._record("obs", obs.to_dict())
        self._new_track = False
        if not (obs.uas_id or obs.mac or obs.extra.get("dji_serial")):
            return None
        tr = self._find_or_create(obs)
        t = obs.timestamp
        tr.last_seen = max(tr.last_seen, t)
        tr.sources.add(obs.source)
        tr.sensors.add(obs.sensor_id)
        if obs.mac:
            tr.macs.add(obs.mac.upper())
        if obs.ssid:
            tr.ssids.add(obs.ssid)
        if obs.rssi is not None:
            tr.rssi = obs.rssi
        if obs.uas_id and (tr.id_type != "serial" or obs.id_type == "serial"):
            tr.uas_id, tr.id_type = obs.uas_id, obs.id_type
        if obs.extra.get("dji_serial"):
            tr.dji_serial = obs.extra["dji_serial"]
        for attr in ("ua_type", "operator_id", "self_id", "product_type", "product_name"):
            v = getattr(obs, attr)
            if v not in (None, ""):
                setattr(tr, attr, v)

        # Aircraft state
        if valid_latlon(obs.lat, obs.lon):
            for k in ("lat", "lon", "alt_geo", "alt_baro", "height", "height_ref", "speed", "vspeed",
                      "track", "status", "h_accuracy_m"):
                v = getattr(obs, k)
                if v is not None:
                    tr.state[k] = v
            tr.state["t"] = t
            if not tr.trail or tr.trail[-1].t < t:
                tr.trail.append(Point(obs.lat, obs.lon, t, obs.alt_geo))
        elif obs.status:
            tr.state["status"] = obs.status

        # Take-off / home point
        if valid_latlon(obs.home_lat, obs.home_lon):
            # keep the first time this home point was seen unless it actually moved
            if tr.home is None or tr.home.kind != "home point" or \
                    haversine_m(tr.home.lat, tr.home.lon, obs.home_lat, obs.home_lon) > 5:
                tr.home = Point(obs.home_lat, obs.home_lon, t, kind="home point", source=obs.source)
        if obs.operator_loc_type == "takeoff" and valid_latlon(obs.operator_lat, obs.operator_lon):
            if tr.home is None or tr.home.kind != "home point" and (
                    tr.home.kind != "take-off (Remote ID)" or
                    haversine_m(tr.home.lat, tr.home.lon, obs.operator_lat, obs.operator_lon) > 5):
                tr.home = Point(obs.operator_lat, obs.operator_lon, t, obs.operator_alt,
                                kind="take-off (Remote ID)", source=obs.source)
        status = tr.state.get("status")
        if valid_latlon(obs.lat, obs.lon):
            low = obs.height is not None and obs.height_ref != "ground" and abs(obs.height) <= 3.0
            if obs.status == "ground" or (obs.status is None and low):
                tr.last_ground = Point(obs.lat, obs.lon, t, obs.alt_geo)
                if tr.home is None:
                    tr.home = Point(obs.lat, obs.lon, t, obs.alt_geo, kind="take-off (inferred)", source=obs.source)
        if tr.last_status == "ground" and status == "airborne":
            tr.takeoff_time = t
            # A watched take-off (or a re-launch from a new spot) beats an inference,
            # but never overrides a home point / take-off the drone itself reported.
            g = tr.last_ground
            if g and (tr.home is None or tr.home.kind.startswith("take-off (") and "Remote ID" not in tr.home.kind):
                tr.home = Point(g.lat, g.lon, g.t, g.alt, kind="take-off (observed)", source=obs.source)
        if status == "emergency" and tr.last_status != "emergency":
            self.alert("critical", f"{tr.id}: drone is broadcasting EMERGENCY status", tr.id)
        tr.last_status = status or tr.last_status

        # Pilot position
        if obs.operator_loc_type in ("live", "fixed", "app") and valid_latlon(obs.operator_lat, obs.operator_lon):
            p = Point(obs.operator_lat, obs.operator_lon, t, obs.operator_alt,
                      kind=obs.operator_loc_type, source=obs.source)
            tr.operator = p
            if not tr.operator_trail or haversine_m(tr.operator_trail[-1].lat, tr.operator_trail[-1].lon,
                                                    p.lat, p.lon) > 2.0 or t - tr.operator_trail[-1].t > 30:
                tr.operator_trail.append(p)

        self._update_identity(tr)
        if self._new_track:
            self.alert("warning", f"New drone detected: {tr.identity.label()} [{tr.uas_id or tr.id}]", tr.id)
        return tr

    def _update_identity(self, tr: Track) -> None:
        labels = [lab for em in self.linked_emitters(tr) for lab in em.labels]
        tr.identity = self.identifier.identify(
            uas_id=tr.uas_id, id_type=tr.id_type, product_type=tr.product_type,
            product_name=tr.product_name, macs=tr.macs, ssids=tr.ssids, ua_type=tr.ua_type,
            self_id=tr.self_id, rf_labels=labels, dji_serial=tr.dji_serial)

    # ------------------------------------------------------------- processing

    def linked_emitters(self, tr: Track) -> list[Emitter]:
        out = []
        for em in self.emitters.values():
            h = (em.track_hint or "").upper()
            if h and ("mac:" + h in tr.keys or "id:" + h in tr.keys or "dji:" + h in tr.keys or h == tr.id.upper()):
                out.append(em)
        return out

    def pilot_estimate(self, tr: Track, now: Optional[float] = None) -> Optional[dict[str, Any]]:
        now = now or time.time()
        rf = None
        for em in self.linked_emitters(tr):
            if em.fix and now - em.fix.timestamp < self.window_s:
                if rf is None or em.fix.cep50_m < rf.cep50_m:
                    rf = em.fix
        if tr.operator and now - tr.operator.t < OPERATOR_FRESH_S:
            src = "DJI DroneID pilot-app GPS" if tr.operator.kind == "app" else \
                  f"Remote ID operator location ({tr.operator.kind})"
            est = {"lat": tr.operator.lat, "lon": tr.operator.lon, "method": "broadcast", "detail": src,
                   "t": tr.operator.t, "accuracy_m": 10.0 if tr.operator.kind != "fixed" else 30.0}
            if rf is not None:
                d = haversine_m(rf.lat, rf.lon, tr.operator.lat, tr.operator.lon)
                est["rf_crosscheck_m"] = round(d)
                if d > max(SPOOF_DISAGREE_M, 3 * rf.cep50_m) and not tr.spoof_alerted:
                    tr.spoof_alerted = True
                    self.alert("critical", f"{tr.id}: broadcast pilot position disagrees with RF fix by "
                                           f"{d:.0f} m – broadcast may be spoofed", tr.id)
            return est
        if rf is not None:
            return {"lat": rf.lat, "lon": rf.lon, "method": "rf", "t": rf.timestamp,
                    "detail": f"RF {rf.method} fix from {rf.n_used} positions ({rf.quality})",
                    "accuracy_m": round(rf.cep50_m)}
        if tr.operator:
            return {"lat": tr.operator.lat, "lon": tr.operator.lon, "method": "stale", "t": tr.operator.t,
                    "detail": f"last broadcast pilot position, {now - tr.operator.t:.0f} s old",
                    "accuracy_m": None}
        if tr.home:
            return {"lat": tr.home.lat, "lon": tr.home.lon, "method": "takeoff", "t": tr.home.t,
                    "detail": f"{tr.home.kind} – pilot is usually near the launch point",
                    "accuracy_m": None}
        return None

    def tick(self, now: Optional[float] = None) -> None:
        now = now or time.time()
        for em in list(self.emitters.values()):
            before = em.fix
            em.solve(now, self.window_s, self.tau_s)
            if em.fix is not None and before is None:
                self.alert("warning", f"RF emitter '{em.id}' located ({em.fix.method}, ±{em.fix.cep50_m:.0f} m)")
            if now - em.last_seen > PRUNE_S:
                del self.emitters[em.id]
        kit = self.kit_position()
        for tr in list(self.tracks.values()):
            if now - tr.last_seen > PRUNE_S:
                for k in tr.keys:
                    if self.index.get(k) == tr.id:
                        del self.index[k]
                del self.tracks[tr.id]
                continue
            self._check_pilot_moved(tr, now)
            if kit and "lat" in tr.state and now - tr.last_seen < ACTIVE_S:
                d = haversine_m(kit.lat, kit.lon, tr.state["lat"], tr.state["lon"])
                inside = d <= self.geofence_m
                if inside and not tr.state.get("_inside"):
                    self.alert("warning", f"{tr.identity.label()} within {d:.0f} m of the kit", tr.id)
                tr.state["_inside"] = inside
            self.pilot_estimate(tr, now)  # runs spoof cross-check

    def _check_pilot_moved(self, tr: Track, now: float) -> None:
        pts = [p for p in tr.operator_trail if now - p.t <= 90]
        if len(pts) < 2 or now - tr.move_alerted_at < 60:
            return
        d = haversine_m(pts[0].lat, pts[0].lon, pts[-1].lat, pts[-1].lon)
        if d >= PILOT_MOVE_ALERT_M:
            tr.move_alerted_at = now
            b = bearing_deg(pts[0].lat, pts[0].lon, pts[-1].lat, pts[-1].lon)
            self.alert("warning", f"{tr.identity.label()}: pilot moved {d:.0f} m heading {b:.0f}° "
                                  f"in {pts[-1].t - pts[0].t:.0f} s", tr.id)

    # ----------------------------------------------------------------- output

    def snapshot(self, now: Optional[float] = None) -> dict[str, Any]:
        now = now or time.time()
        kit = self.kit_position()
        tracks = []
        for tr in sorted(self.tracks.values(), key=lambda t: -t.last_seen):
            pilot = self.pilot_estimate(tr, now)
            d: dict[str, Any] = {
                "id": tr.id, "uas_id": tr.uas_id, "id_type": tr.id_type, "dji_serial": tr.dji_serial,
                "operator_id": tr.operator_id, "self_id": tr.self_id,
                "identity": tr.identity.to_dict(), "sources": sorted(tr.sources),
                "sensors": sorted(tr.sensors), "macs": sorted(tr.macs), "ssids": sorted(tr.ssids),
                "rssi": tr.rssi, "first_seen": tr.first_seen, "last_seen": tr.last_seen,
                "active": now - tr.last_seen < ACTIVE_S, "takeoff_time": tr.takeoff_time,
                "state": {k: v for k, v in tr.state.items() if not k.startswith("_")},
                "home": tr.home.to_dict() if tr.home else None,
                "operator": tr.operator.to_dict() if tr.operator else None,
                "pilot": pilot,
                "trail": [[p.lat, p.lon] for p in list(tr.trail)[-400:]],
                "operator_trail": [[p.lat, p.lon, p.t] for p in list(tr.operator_trail)[-400:]],
                "emitters": [em.id for em in self.linked_emitters(tr)],
            }
            if kit and "lat" in tr.state:
                d["range_m"] = round(haversine_m(kit.lat, kit.lon, tr.state["lat"], tr.state["lon"]))
                d["bearing_deg"] = round(bearing_deg(kit.lat, kit.lon, tr.state["lat"], tr.state["lon"]))
            if kit and pilot:
                d["pilot_range_m"] = round(haversine_m(kit.lat, kit.lon, pilot["lat"], pilot["lon"]))
                d["pilot_bearing_deg"] = round(bearing_deg(kit.lat, kit.lon, pilot["lat"], pilot["lon"]))
            tracks.append(d)
        return {
            "t": now,
            "kit": kit.to_dict() if kit else None,
            "sensors": [s.to_dict() for s in self.sensors.values()],
            "tracks": tracks,
            "emitters": [em.to_dict() for em in self.emitters.values()],
            "alerts": list(self.alerts)[-50:],
            "counters": self.counters,
            "geofence_m": self.geofence_m,
        }

    def export_geojson(self, track_id: str) -> Optional[dict[str, Any]]:
        tr = self.tracks.get(track_id)
        if tr is None:
            return None
        feats = []
        if tr.trail:
            feats.append({"type": "Feature", "properties": {"name": "drone path", "id": tr.id},
                          "geometry": {"type": "LineString",
                                       "coordinates": [[p.lon, p.lat] + ([p.alt] if p.alt is not None else [])
                                                       for p in tr.trail]}})
        if tr.operator_trail:
            feats.append({"type": "Feature", "properties": {"name": "pilot path"},
                          "geometry": {"type": "LineString",
                                       "coordinates": [[p.lon, p.lat] for p in tr.operator_trail]}})
        if tr.home:
            feats.append({"type": "Feature", "properties": {"name": tr.home.kind},
                          "geometry": {"type": "Point", "coordinates": [tr.home.lon, tr.home.lat]}})
        pilot = self.pilot_estimate(tr)
        if pilot:
            feats.append({"type": "Feature", "properties": {"name": "pilot estimate", **pilot},
                          "geometry": {"type": "Point", "coordinates": [pilot["lon"], pilot["lat"]]}})
        return {"type": "FeatureCollection", "properties": {"id": tr.id, "uas_id": tr.uas_id,
                                                            "identity": tr.identity.to_dict()},
                "features": feats}

    def export_kml(self, track_id: str) -> Optional[str]:
        gj = self.export_geojson(track_id)
        if gj is None:
            return None
        from xml.sax.saxutils import escape
        parts = ['<?xml version="1.0" encoding="UTF-8"?>',
                 '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
                 f"<name>{escape(track_id)}</name>"]
        for f in gj["features"]:
            g = f["geometry"]
            name = escape(str(f["properties"].get("name", "")))
            if g["type"] == "Point":
                c = g["coordinates"]
                parts.append(f"<Placemark><name>{name}</name><Point><coordinates>{c[0]},{c[1]}</coordinates>"
                             "</Point></Placemark>")
            else:
                coords = " ".join(",".join(str(v) for v in c) for c in g["coordinates"])
                parts.append(f"<Placemark><name>{name}</name><LineString><coordinates>{coords}"
                             "</coordinates></LineString></Placemark>")
        parts.append("</Document></kml>")
        return "\n".join(parts)

    def close(self) -> None:
        if self._log:
            self._log.close()
