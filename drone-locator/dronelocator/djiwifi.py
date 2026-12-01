"""DJI proprietary "DroneID" flight-information records.

DJI aircraft have broadcast their own telemetry since ~2017, separately from
ASTM Remote ID:

* Wi-Fi-linked models (Spark, Mavic Air, Mini 1/SE, Tello-class) put it in a
  vendor-specific element (OUI ``26:37:12``) of their Wi-Fi beacons. Any
  monitor-mode Wi-Fi adapter can hear it.
* OcuSync / O2 / O3 / O4 models send it as a separate burst on the video
  link. That needs an SDR (e.g. AntSDR E200 with the open DroneID firmware);
  the SDR's decoder then feeds this program over the network.

The "flight registration" record includes drone position, **home point**
(take-off / return-to-home location) and – in version 2 – the **pilot app's
GPS position**.

Layouts come from public reverse engineering: Kismet's ``dot11_ie_221_dji_droneid``
parser and Schiller et al., "Drone Security and the Mysterious Case of DJI's
DroneID", NDSS 2023 (github.com/RUB-SysSec/DroneSecurity). DJI has never
published the format and changes firmware, so every decoded value goes
through sanity checks before it is trusted.
"""

from __future__ import annotations

import math
import struct
from typing import Any, Optional

from .geo import valid_latlon

DJI_OUI = bytes.fromhex("263712")
SUBCMD_FLIGHT_REG = 0x10
SUBCMD_FLIGHT_PURPOSE = 0x11

# raw value is radians * 1e7  ->  degrees = raw / (1e7 * pi / 180)  (≈ raw / 174533)
_RAD1E7_TO_DEG = 1e7 * math.pi / 180.0


def _coord(raw: int) -> float:
    return raw / _RAD1E7_TO_DEG


def _pair(lat_raw: int, lon_raw: int) -> tuple[Optional[float], Optional[float]]:
    lat, lon = _coord(lat_raw), _coord(lon_raw)
    return (lat, lon) if valid_latlon(lat, lon) else (None, None)


def parse_flight_record(rec: bytes) -> Optional[dict[str, Any]]:
    """Parse a flight-registration record starting at its version byte."""
    if len(rec) < 55:
        return None
    version = rec[0]
    seq, state = struct.unpack_from("<HH", rec, 1)
    serial = rec[5:21].split(b"\x00", 1)[0].decode("ascii", "replace").strip()
    lon_raw, lat_raw = struct.unpack_from("<ii", rec, 21)
    alt, height, vn, ve, vu = struct.unpack_from("<hhhhh", rec, 29)
    out: dict[str, Any] = {"dji_version": version, "seq": seq, "state_info": state, "serial": serial}
    out["lat"], out["lon"] = _pair(lat_raw, lon_raw)
    out["alt_geo"] = float(alt)
    out["height"] = height / 10.0
    out["v_north"], out["v_east"], out["v_up"] = vn / 100.0, ve / 100.0, vu / 100.0

    if version >= 2 and len(rec) >= 67:
        # v2: yaw(2) gps_time(8) app_lat(4) app_lon(4) home_lon(4) home_lat(4) type(1) uuid_len(1) uuid
        app_lat, app_lon, home_lon, home_lat = struct.unpack_from("<iiii", rec, 49)
        out["operator_lat"], out["operator_lon"] = _pair(app_lat, app_lon)
        out["home_lat"], out["home_lon"] = _pair(home_lat, home_lon)
        out["product_type"] = rec[65]
        out["gps_time_ms"] = struct.unpack_from("<Q", rec, 41)[0]
    else:
        # v1: pitch(2) roll(2) yaw(2) home_lon(4) home_lat(4) type(1) uuid_len(1) uuid
        home_lon, home_lat = struct.unpack_from("<ii", rec, 45)
        out["home_lat"], out["home_lon"] = _pair(home_lat, home_lon)
        out["product_type"] = rec[53]

    # Plausibility: reject records whose numbers are clearly garbage.
    if abs(alt) > 12000 or not serial.isprintable():
        return None
    out["speed"] = math.hypot(out["v_north"], out["v_east"])
    if out["speed"] > 120:
        return None
    out["track"] = (math.degrees(math.atan2(out["v_east"], out["v_north"])) + 360) % 360
    return out


def parse_vendor_ie(info: bytes) -> Optional[dict[str, Any]]:
    """Body of a DJI vendor-specific element (ID 221) from a Wi-Fi beacon.

    Observed layout: OUI 26:37:12, three vendor bytes (commonly 58 62 13),
    subcommand, then the record. The subcommand offset is searched rather than
    hard-coded because it has moved between firmware generations.
    """
    if len(info) < 10 or info[:3] != DJI_OUI:
        return None
    for off in (6, 4, 5, 3, 7):
        if off >= len(info) or info[off] != SUBCMD_FLIGHT_REG:
            continue
        rec = parse_flight_record(info[off + 1:])
        if rec and rec["dji_version"] in (1, 2):
            return rec
    return None


def parse_ocusync_payload(payload: bytes) -> Optional[dict[str, Any]]:
    """Payload of a decoded OcuSync DroneID burst: pkt_len, unk, version, ..."""
    if len(payload) < 3:
        return None
    return parse_flight_record(payload[2:])


# --- encoder for simulator/tests ------------------------------------------------

def build_vendor_ie(serial: str, lat: float, lon: float, home_lat: float, home_lon: float,
                    product_type: int, alt: int = 100, height_m: float = 50.0,
                    app_lat: float | None = None, app_lon: float | None = None,
                    v_north: float = 0.0, v_east: float = 0.0, seq: int = 0) -> bytes:
    def r(x: float) -> int:
        return round(x * _RAD1E7_TO_DEG)
    version = 2 if app_lat is not None else 1
    body = (bytes([version]) + struct.pack("<HH", seq, 0x0001)
            + serial.encode()[:16].ljust(16, b"\x00")
            + struct.pack("<ii", r(lon), r(lat))
            + struct.pack("<hhhhh", alt, round(height_m * 10), round(v_north * 100), round(v_east * 100), 0))
    if version == 2:
        body += (struct.pack("<h", 0) + struct.pack("<Q", 0)
                 + struct.pack("<iiii", r(app_lat), r(app_lon), r(home_lon), r(home_lat)))
    else:
        body += struct.pack("<hhh", 0, 0, 0) + struct.pack("<ii", r(home_lon), r(home_lat))
    body += bytes([product_type, 20]) + b"\x00" * 20
    return DJI_OUI + bytes([0x58, 0x62, 0x13, SUBCMD_FLIGHT_REG]) + body
