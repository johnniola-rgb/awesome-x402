"""Turn decoded frames and external JSON into ``Observation`` / ``EmitterReport``
/ ``SensorFix`` objects.

External sensors (ESP32 receivers on USB serial, remote nodes over UDP or
HTTP, an SDR's DJI DroneID decoder) send one JSON object per message. The
native schema is documented in ``docs/SENSOR_PROTOCOL.md``; on top of that,
field names used by common open-source decoders are recognised through the
alias table below, and nested objects/lists are flattened first, so most
existing receivers work without changes. Add aliases here if yours does not.
"""

from __future__ import annotations

import time
from typing import Any, Iterable, Optional, Union

from . import djiwifi, remoteid
from .models import EmitterReport, Observation, SensorFix

Parsed = Union[Observation, EmitterReport, SensorFix]


def observation_from_remoteid(messages: list[dict[str, Any]], source: str, *, mac: str | None = None,
                              rssi: float | None = None, sensor_id: str = "local",
                              ssid: str | None = None, channel: int | None = None,
                              timestamp: float | None = None) -> Optional[Observation]:
    if not messages:
        return None
    f = remoteid.merge_messages(messages)
    obs = Observation(source=source, sensor_id=sensor_id, timestamp=timestamp or time.time(),
                      mac=mac, rssi=rssi, ssid=ssid, channel=channel)
    for k, v in f.items():
        if hasattr(obs, k):
            setattr(obs, k, v)
    obs.extra["message_types"] = sorted({m["type"] for m in messages})
    return obs


def observation_from_dji(rec: dict[str, Any], source: str, *, mac: str | None = None,
                         rssi: float | None = None, sensor_id: str = "local", ssid: str | None = None,
                         channel: int | None = None, timestamp: float | None = None) -> Observation:
    obs = Observation(source=source, sensor_id=sensor_id, timestamp=timestamp or time.time(), mac=mac,
                      rssi=rssi, ssid=ssid, channel=channel)
    for k in ("lat", "lon", "alt_geo", "height", "speed", "track", "home_lat", "home_lon",
              "operator_lat", "operator_lon", "product_type"):
        if rec.get(k) is not None:
            setattr(obs, k, rec[k])
    if obs.operator_lat is not None:
        obs.operator_loc_type = "app"
    obs.ua_type = "Helicopter or multirotor"   # every DJI DroneID product is a multirotor
    obs.vspeed = rec.get("v_up")
    obs.height_ref = "takeoff"
    obs.status = "airborne" if (rec.get("height") or 0) > 2 else None
    obs.extra["dji_serial"] = rec.get("serial") or None
    obs.extra["dji_version"] = rec.get("dji_version")
    return obs


# --------------------------------------------------------------------- JSON

ALIASES = {
    "uas_id": ["uas_id", "serial", "serial_number", "serialnumber", "sn", "basic_id", "id", "drone_id",
               "basic_id_id", "uasid"],
    "lat": ["lat", "location_vector_message_latitude", "latitude", "drone_lat", "drone_latitude", "location_latitude"],
    "lon": ["lon", "location_vector_message_longitude", "lng", "longitude", "drone_lon", "drone_longitude", "location_longitude"],
    "alt_geo": ["alt_geo", "altitude", "geodetic_altitude", "alt", "drone_alt", "geo_alt"],
    "alt_baro": ["alt_baro", "pressure_altitude", "baro_alt"],
    "height": ["height", "height_agl", "height_above_takeoff", "agl"],
    "speed": ["speed", "ground_speed", "horizontal_speed", "speed_horizontal"],
    "vspeed": ["vspeed", "vertical_speed", "speed_vertical", "climb"],
    "track": ["track", "direction", "course", "heading", "track_direction"],
    "operator_lat": ["operator_lat", "pilot_lat", "app_lat", "operator_latitude", "pilot_latitude",
                     "system_latitude", "gcs_lat", "system_message_latitude", "system_message_operator_lat"],
    "operator_lon": ["operator_lon", "pilot_lon", "app_lon", "operator_longitude", "pilot_longitude",
                     "system_longitude", "gcs_lon", "operator_lng", "system_message_longitude",
                     "system_message_operator_lon"],
    "operator_alt": ["operator_alt", "pilot_alt", "operator_altitude", "operator_alt_geo"],
    "home_lat": ["home_lat", "latitude_home", "home_latitude", "takeoff_lat"],
    "home_lon": ["home_lon", "longitude_home", "home_longitude", "takeoff_lon", "home_lng"],
    "rssi": ["rssi", "signal", "signal_dbm", "rssi_dbm"],
    "mac": ["mac", "mac_address", "addr", "address", "bssid", "src_mac"],
    "ssid": ["ssid"],
    "operator_id": ["operator_id", "operatorid"],
    "self_id": ["self_id", "description", "self_id_text", "text"],
    "ua_type": ["ua_type", "uatype", "aircraft_type"],
    "id_type": ["id_type", "idtype"],
    "status": ["status", "op_status"],
    "operator_loc_type": ["operator_loc_type", "operator_location_type", "location_type",
                          "system_message_operator_location_type", "system_message_operator_loc_type",
                          "system_message_location_type"],
    "product_name": ["product_name", "model", "device_type_name", "drone_type", "product"],
    "product_type": ["product_type", "device_type", "producttype"],
}


def _flatten(d: Any, out: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    if isinstance(d, dict):
        for k, v in d.items():
            key = str(k).strip().lower().replace(" ", "_").replace("-", "_").replace("/", "_")
            if isinstance(v, (dict, list)):
                _flatten(v, out, key + "_")
                # Also expose children un-prefixed, except for sub-objects that describe
                # the pilot/home, whose "latitude" must not be mistaken for the drone's.
                if not any(w in key for w in ("system", "operator", "pilot", "home", "takeoff")):
                    _flatten(v, out, "")
            else:
                out.setdefault(prefix + key, v)
    elif isinstance(d, list):
        for item in d:
            _flatten(item, out, prefix)
    return out


def _num(v: Any) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def _norm_id_type(v: Any) -> Optional[str]:
    s = str(v).lower()
    if "serial" in s or s == "1":
        return "serial"
    if "caa" in s or "registration" in s or s == "2":
        return "caa"
    if "utm" in s or s == "3":
        return "utm"
    if "session" in s or s == "4":
        return "session"
    return None


def _norm_loc_type(v: Any) -> Optional[str]:
    s = str(v).lower()
    if "take" in s or s == "0":
        return "takeoff"
    if "live" in s or "dynamic" in s or "gnss" in s or s == "1":
        return "live"
    if "fix" in s or s == "2":
        return "fixed"
    if "app" in s:
        return "app"
    return None


def parse_json_message(msg: dict[str, Any], default_sensor: str = "remote") -> list[Parsed]:
    """Parse one JSON object from an external sensor. Unknown input -> []."""
    mtype = str(msg.get("type", "")).lower()
    sensor_id = str(msg.get("sensor_id") or msg.get("node") or default_sensor)
    ts = _num(msg.get("timestamp")) or time.time()
    if ts > 1e12:
        ts /= 1000.0  # milliseconds

    if mtype in ("sensor", "position", "gps"):
        lat, lon = _num(msg.get("lat")), _num(msg.get("lon"))
        if lat is None or lon is None:
            return []
        return [SensorFix(sensor_id, lat, lon, ts, _num(msg.get("accuracy_m")), _num(msg.get("heading_deg")),
                          source=str(msg.get("source", "remote")))]

    if mtype in ("bearing", "rssi"):
        lat, lon = _num(msg.get("sensor_lat")), _num(msg.get("sensor_lon"))
        if lat is None or lon is None:
            return []
        rep = EmitterReport(kind=mtype, emitter_id=str(msg.get("emitter_id") or msg.get("freq_mhz") or "unknown"),
                            sensor_id=sensor_id, sensor_lat=lat, sensor_lon=lon, timestamp=ts,
                            bearing_deg=_num(msg.get("bearing_deg")), sigma_deg=_num(msg.get("sigma_deg")) or 8.0,
                            rssi=_num(msg.get("rssi")), freq_mhz=_num(msg.get("freq_mhz")),
                            label=msg.get("label"), track_hint=msg.get("track_hint"))
        if mtype == "bearing" and rep.bearing_deg is None or mtype == "rssi" and rep.rssi is None:
            return []
        return [rep]

    if mtype == "raw":
        return parse_raw(str(msg.get("transport", "")), str(msg.get("payload_hex", "")),
                         mac=msg.get("mac"), rssi=_num(msg.get("rssi")), sensor_id=sensor_id,
                         timestamp=ts, ssid=msg.get("ssid"))

    # Anything else: treat as an already-decoded drone observation.
    flat = _flatten(msg, {})
    canon: dict[str, Any] = {}
    for c, aliases in ALIASES.items():      # first alias in list order wins
        for a in aliases:
            if flat.get(a) not in (None, ""):
                canon[c] = flat[a]
                break
    if not any(k in canon for k in ("uas_id", "mac", "lat")):
        return []
    src = str(msg.get("source") or ("dji-ocusync" if "dji" in mtype else "json"))
    obs = Observation(source=src, sensor_id=sensor_id, timestamp=ts)
    for k in ("lat", "lon", "alt_geo", "alt_baro", "height", "speed", "vspeed", "track", "operator_lat",
              "operator_lon", "operator_alt", "home_lat", "home_lon", "rssi"):
        if k in canon:
            setattr(obs, k, _num(canon[k]))
    for k in ("uas_id", "mac", "ssid", "operator_id", "self_id", "ua_type", "status", "product_name"):
        if k in canon:
            setattr(obs, k, str(canon[k]))
    if "product_type" in canon:
        pt = _num(canon["product_type"])
        if pt is not None and pt == int(pt):
            obs.product_type = int(pt)
        else:
            obs.product_name = obs.product_name or str(canon["product_type"])
    obs.id_type = _norm_id_type(canon.get("id_type", "serial" if obs.uas_id else ""))
    lt = canon.get("operator_loc_type")
    obs.operator_loc_type = _norm_loc_type(lt) if lt is not None else (
        "live" if obs.operator_lat is not None else None)
    if src.startswith("dji"):
        obs.extra["dji_serial"] = obs.uas_id
        if obs.operator_lat is not None and lt is None:
            obs.operator_loc_type = "app"
    return [obs]


def parse_raw(transport: str, payload_hex: str, *, mac: str | None = None, rssi: float | None = None,
              sensor_id: str = "remote", timestamp: float | None = None, ssid: str | None = None) -> list[Parsed]:
    """Decode a raw frame captured by an external receiver (e.g. an ESP32)."""
    try:
        data = bytes.fromhex(payload_hex.replace(":", "").replace(" ", ""))
    except ValueError:
        return []
    t = transport.lower()
    try:
        if t in ("ble", "ble_service_data"):
            msgs, src = remoteid.parse_ble_service_data(data), "ble"
        elif t == "ble_adv":
            msgs, src = remoteid.parse_ble_advertisement(data), "ble"
        elif t in ("wifi_beacon", "wifi_beacon_ie"):
            msgs, src = remoteid.parse_beacon_vendor_ie(data), "wifi-beacon"
        elif t == "wifi_nan":
            msgs, src = remoteid.parse_nan_action_frame(data), "wifi-nan"
        elif t in ("dji_ie", "dji_wifi"):
            rec = djiwifi.parse_vendor_ie(data)
            return [observation_from_dji(rec, "dji-wifi", mac=mac, rssi=rssi, sensor_id=sensor_id,
                                         timestamp=timestamp, ssid=ssid)] if rec else []
        elif t in ("dji_ocusync", "droneid"):
            rec = djiwifi.parse_ocusync_payload(data)
            return [observation_from_dji(rec, "dji-ocusync", rssi=rssi, sensor_id=sensor_id,
                                         timestamp=timestamp)] if rec else []
        else:
            return []
    except remoteid.RemoteIDError:
        return []
    obs = observation_from_remoteid(msgs, src, mac=mac, rssi=rssi, sensor_id=sensor_id, ssid=ssid,
                                    timestamp=timestamp)
    return [obs] if obs else []


def parse_lines(lines: Iterable[str], default_sensor: str = "remote") -> list[Parsed]:
    import json
    out: list[Parsed] = []
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            out.extend(parse_json_message(json.loads(line), default_sensor))
        except (ValueError, TypeError):
            continue
    return out
