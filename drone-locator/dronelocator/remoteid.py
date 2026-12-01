"""ASTM F3411 / ASD-STAN EN 4709-002 broadcast Remote ID decoder.

This is the standard that FAA Part 89 ("Standard Remote ID" and broadcast
modules) and the EU use. Every compliant drone broadcasts, at least once per
second, over Bluetooth 4 legacy advertising, Bluetooth 5 Long Range, Wi-Fi
Beacon and/or Wi-Fi NAN (Aware):

* Basic ID      – serial number (ANSI/CTA-2063-A) or registration, aircraft type
* Location      – drone lat/lon/altitude/height/speed/track/status
* System        – **operator (pilot) location**, and whether that location is the
                  live ground-station position, a fixed position, or the
                  **take-off location**
* Self-ID, Operator ID, Authentication

Byte layouts follow the reference implementation, opendroneid-core-c
(``libopendroneid/opendroneid.h``, ``wifi.c``). Everything is little endian;
the first bit-field in each C struct is the least significant bits.

The module only *receives*. The encode helpers exist so the simulator and the
tests exercise exactly the same decode path the radios do.
"""

from __future__ import annotations

import struct
from typing import Any, Iterable, Optional

MESSAGE_SIZE = 25

MSG_BASIC_ID = 0x0
MSG_LOCATION = 0x1
MSG_AUTH = 0x2
MSG_SELF_ID = 0x3
MSG_SYSTEM = 0x4
MSG_OPERATOR_ID = 0x5
MSG_PACK = 0xF

# Transport constants
BLE_SERVICE_UUID16 = 0xFFFA                       # ASTM International, assigned by the Bluetooth SIG
BLE_SERVICE_UUID = "0000fffa-0000-1000-8000-00805f9b34fb"
APP_CODE_ODID = 0x0D
WIFI_BEACON_OUI = bytes.fromhex("FA0BBC")         # ASD-STAN
WIFI_BEACON_OUI_TYPE = 0x0D
WIFI_ALLIANCE_OUI = bytes.fromhex("506F9A")
NAN_OUI_TYPE = 0x13
NAN_SERVICE_ID = bytes.fromhex("8869199D9209")    # first 6 bytes of SHA-256("org.opendroneid.remoteid")

ID_TYPES = {0: "none", 1: "serial", 2: "caa", 3: "utm", 4: "session"}
UA_TYPES = {
    0: "Undeclared", 1: "Aeroplane (fixed wing)", 2: "Helicopter or multirotor",
    3: "Gyroplane", 4: "Hybrid lift (VTOL)", 5: "Ornithopter", 6: "Glider", 7: "Kite",
    8: "Free balloon", 9: "Captive balloon", 10: "Airship", 11: "Free-fall parachute",
    12: "Rocket", 13: "Tethered powered aircraft", 14: "Ground obstacle", 15: "Other",
}
STATUSES = {0: "undeclared", 1: "ground", 2: "airborne", 3: "emergency", 4: "remote-id-failure"}
OPERATOR_LOCATION_TYPES = {0: "takeoff", 1: "live", 2: "fixed"}
H_ACCURACY_M = {1: 18520, 2: 7408, 3: 3704, 4: 1852, 5: 926, 6: 555.6, 7: 185.2,
                8: 92.6, 9: 30, 10: 10, 11: 3, 12: 1}
V_ACCURACY_M = {1: 150, 2: 45, 3: 25, 4: 10, 5: 3, 6: 1}
UNIX_2019 = 1546300800  # Remote ID timestamps count seconds from 2019-01-01T00:00:00Z


class RemoteIDError(ValueError):
    pass


# ---------------------------------------------------------------------------
# field codecs
# ---------------------------------------------------------------------------

def _alt(raw: int) -> Optional[float]:
    return None if raw == 0 else raw * 0.5 - 1000.0  # encoded 0 == -1000 m == "invalid"


def _latlon(raw: int) -> float:
    return raw / 1e7


def _text(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("ascii", "replace").strip()


# ---------------------------------------------------------------------------
# message decoding
# ---------------------------------------------------------------------------

def decode_message(msg: bytes) -> dict[str, Any]:
    """Decode one 25-byte message. Returns a dict with a ``type`` key.

    Message packs are expanded with :func:`decode_messages`; passing one here
    returns ``{"type": "pack", "messages": [...]}``.
    """
    if len(msg) < MESSAGE_SIZE and (not msg or msg[0] >> 4 != MSG_PACK):
        raise RemoteIDError(f"message too short ({len(msg)} bytes)")
    mtype = msg[0] >> 4
    version = msg[0] & 0x0F

    if mtype == MSG_BASIC_ID:
        return {
            "type": "basic_id", "version": version,
            "id_type": ID_TYPES.get(msg[1] >> 4, f"reserved-{msg[1] >> 4}"),
            "ua_type": UA_TYPES.get(msg[1] & 0x0F, "Other"),
            "uas_id": _text(msg[2:22]),
        }

    if mtype == MSG_LOCATION:
        flags = msg[1]
        status = flags >> 4
        height_type = (flags >> 2) & 1
        ew = (flags >> 1) & 1
        mult = flags & 1
        direction = msg[2] + (180 if ew else 0)
        speed = msg[3] * 0.75 + 255 * 0.25 if mult else msg[3] * 0.25
        vspeed = struct.unpack_from("<b", msg, 4)[0] * 0.5
        lat, lon = struct.unpack_from("<ii", msg, 5)
        alt_baro, alt_geo, height = struct.unpack_from("<HHH", msg, 13)
        ts = struct.unpack_from("<H", msg, 21)[0]
        return {
            "type": "location", "version": version,
            "status": STATUSES.get(status, f"reserved-{status}"),
            "height_ref": "ground" if height_type else "takeoff",
            "track": None if direction > 360 else direction % 360,
            "speed": None if (mult and msg[3] == 255) else speed,
            "vspeed": None if abs(vspeed - 63.0) < 1e-9 else vspeed,
            "lat": _latlon(lat), "lon": _latlon(lon),
            "alt_baro": _alt(alt_baro), "alt_geo": _alt(alt_geo), "height": _alt(height),
            "h_accuracy_m": H_ACCURACY_M.get(msg[19] & 0x0F),
            "v_accuracy_m": V_ACCURACY_M.get(msg[19] >> 4),
            "timestamp_s_after_hour": None if ts == 0xFFFF else ts / 10.0,
        }

    if mtype == MSG_SYSTEM:
        flags = msg[1]
        op_lat, op_lon = struct.unpack_from("<ii", msg, 2)
        area_count = struct.unpack_from("<H", msg, 10)[0]
        area_radius = msg[12] * 10
        op_alt = struct.unpack_from("<H", msg, 18)[0]
        ts = struct.unpack_from("<I", msg, 20)[0]
        return {
            "type": "system", "version": version,
            "operator_loc_type": OPERATOR_LOCATION_TYPES.get(flags & 0x03, "reserved"),
            "classification": "EU" if (flags >> 2) & 0x07 == 1 else "undeclared",
            "operator_lat": _latlon(op_lat), "operator_lon": _latlon(op_lon),
            "operator_alt": _alt(op_alt),
            "area_count": area_count, "area_radius_m": area_radius,
            "timestamp": UNIX_2019 + ts if ts else None,
        }

    if mtype == MSG_SELF_ID:
        return {"type": "self_id", "version": version, "desc_type": msg[1], "text": _text(msg[2:25])}

    if mtype == MSG_OPERATOR_ID:
        return {"type": "operator_id", "version": version, "operator_id_type": msg[1],
                "operator_id": _text(msg[2:22])}

    if mtype == MSG_AUTH:
        return {"type": "auth", "version": version, "auth_type": msg[1] >> 4, "page": msg[1] & 0x0F}

    if mtype == MSG_PACK:
        return {"type": "pack", "version": version, "messages": decode_pack(msg)}

    raise RemoteIDError(f"unknown message type 0x{mtype:x}")


def decode_pack(data: bytes) -> list[dict[str, Any]]:
    if len(data) < 3 or data[0] >> 4 != MSG_PACK:
        raise RemoteIDError("not a message pack")
    size, count = data[1], data[2]
    if size != MESSAGE_SIZE:
        raise RemoteIDError(f"unexpected pack message size {size}")
    if count > 9 or len(data) < 3 + size * count:
        raise RemoteIDError("truncated message pack")
    out = []
    for i in range(count):
        chunk = data[3 + i * size: 3 + (i + 1) * size]
        if chunk[0] >> 4 == MSG_PACK:
            continue  # packs may not nest
        try:
            out.append(decode_message(chunk))
        except RemoteIDError:
            continue
    return out


def decode_messages(data: bytes) -> list[dict[str, Any]]:
    """Decode a single message or a pack into a flat list of messages."""
    if not data:
        return []
    if data[0] >> 4 == MSG_PACK:
        return decode_pack(data)
    return [decode_message(data[:MESSAGE_SIZE])]


def merge_messages(messages: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Collapse decoded messages into the field names used by ``Observation``."""
    out: dict[str, Any] = {}
    for m in messages:
        t = m.get("type")
        if t == "basic_id":
            # A drone may send two Basic IDs (e.g. serial + session id); prefer the serial.
            if m["uas_id"] and (out.get("id_type") != "serial" or m["id_type"] == "serial"):
                out.update(uas_id=m["uas_id"], id_type=m["id_type"], ua_type=m["ua_type"])
        elif t == "location":
            for k in ("status", "height_ref", "track", "speed", "vspeed", "lat", "lon",
                      "alt_baro", "alt_geo", "height", "h_accuracy_m"):
                out[k] = m[k]
        elif t == "system":
            out.update(operator_lat=m["operator_lat"], operator_lon=m["operator_lon"],
                       operator_alt=m["operator_alt"], operator_loc_type=m["operator_loc_type"])
        elif t == "self_id" and m["text"]:
            out["self_id"] = m["text"]
        elif t == "operator_id" and m["operator_id"]:
            out["operator_id"] = m["operator_id"]
    return out


# ---------------------------------------------------------------------------
# transports
# ---------------------------------------------------------------------------

def parse_ble_service_data(data: bytes) -> list[dict[str, Any]]:
    """Payload of the 0xFFFA service-data AD structure (UUID already stripped):
    app code 0x0D, message counter, then a message or a message pack."""
    if len(data) < 2 + 1 or data[0] != APP_CODE_ODID:
        return []
    return decode_messages(data[2:])


def parse_ble_advertisement(adv: bytes) -> list[dict[str, Any]]:
    """Parse a full raw BLE advertising payload (sequence of AD structures)."""
    i = 0
    while i < len(adv):
        ln = adv[i]
        if ln == 0 or i + 1 + ln > len(adv):
            break
        ad_type = adv[i + 1]
        body = adv[i + 2: i + 1 + ln]
        if ad_type == 0x16 and len(body) >= 2 and struct.unpack_from("<H", body)[0] == BLE_SERVICE_UUID16:
            return parse_ble_service_data(body[2:])
        i += 1 + ln
    return []


def parse_beacon_vendor_ie(info: bytes) -> list[dict[str, Any]]:
    """Body of an 802.11 vendor-specific element (ID 221) in a beacon."""
    if len(info) < 5 or info[:3] != WIFI_BEACON_OUI or info[3] != WIFI_BEACON_OUI_TYPE:
        return []
    return decode_messages(info[5:])  # skip OUI(3), type(1), counter(1)


def parse_nan_action_frame(body: bytes) -> list[dict[str, Any]]:
    """Body of an 802.11 public action frame carrying a Wi-Fi NAN Service
    Discovery Frame with the Open Drone ID service.

    Layout: category 0x04, action 0x09, OUI 50:6F:9A, OUI type 0x13, then NAN
    attributes ``id(1) len(2,LE) body``. The Service Descriptor Attribute
    (id 0x03) carries service ID, instance IDs, service control, the optional
    fields that control selects, and finally the service info:
    ``counter(1) + message pack``.
    """
    if len(body) < 6 or body[0] != 0x04 or body[1] != 0x09:
        return []
    if body[2:5] != WIFI_ALLIANCE_OUI or body[5] != NAN_OUI_TYPE:
        return []
    i = 6
    while i + 3 <= len(body):
        attr_id = body[i]
        attr_len = struct.unpack_from("<H", body, i + 1)[0]
        attr = body[i + 3: i + 3 + attr_len]
        i += 3 + attr_len
        if attr_id != 0x03 or len(attr) < 9 or attr[:6] != NAN_SERVICE_ID:
            continue
        control = attr[8]
        j = 9
        if control & 0x40:            # binding bitmap
            j += 2
        if control & 0x04:            # matching filter
            j += 1 + (attr[j] if j < len(attr) else 0)
        if control & 0x08:            # service response filter
            j += 1 + (attr[j] if j < len(attr) else 0)
        if not control & 0x10 or j >= len(attr):
            continue                  # no service info
        info_len = attr[j]
        info = attr[j + 1: j + 1 + info_len]
        if len(info) >= 2:
            return decode_messages(info[1:])  # skip message counter
    return []


# ---------------------------------------------------------------------------
# encoders (simulator and tests only – this tool never transmits)
# ---------------------------------------------------------------------------

def _enc_alt(alt: Optional[float]) -> int:
    if alt is None:
        return 0
    return max(0, min(0xFFFF, round((alt + 1000.0) / 0.5)))


def encode_basic_id(uas_id: str, id_type: int = 1, ua_type: int = 2, version: int = 2) -> bytes:
    raw = uas_id.encode("ascii")[:20].ljust(20, b"\x00")
    return bytes([MSG_BASIC_ID << 4 | version, id_type << 4 | ua_type]) + raw + b"\x00" * 3


def encode_location(lat: float, lon: float, alt_geo: float | None = None, height: float | None = None,
                    speed: float = 0.0, track: float = 0.0, vspeed: float = 0.0, status: int = 2,
                    h_acc: int = 10, version: int = 2, alt_baro: float | None = None,
                    ts_tenths: int = 0xFFFF) -> bytes:
    t = round(track) % 360
    ew = 1 if t >= 180 else 0
    if speed <= 255 * 0.25:
        mult, s = 0, round(speed / 0.25)
    else:
        mult, s = 1, min(254, round((speed - 255 * 0.25) / 0.75))
    flags = status << 4 | ew << 1 | mult
    return (bytes([MSG_LOCATION << 4 | version, flags, t - 180 * ew, s])
            + struct.pack("<b", max(-126, min(126, round(vspeed / 0.5))))
            + struct.pack("<ii", round(lat * 1e7), round(lon * 1e7))
            + struct.pack("<HHH", _enc_alt(alt_baro), _enc_alt(alt_geo), _enc_alt(height))
            + bytes([h_acc & 0x0F | 4 << 4, 0])
            + struct.pack("<H", ts_tenths) + b"\x00\x00")


def encode_system(op_lat: float, op_lon: float, loc_type: int = 1, op_alt: float | None = None,
                  timestamp: float | None = None, version: int = 2) -> bytes:
    ts = 0 if timestamp is None else max(0, int(timestamp) - UNIX_2019)
    return (bytes([MSG_SYSTEM << 4 | version, loc_type & 0x03])
            + struct.pack("<ii", round(op_lat * 1e7), round(op_lon * 1e7))
            + struct.pack("<H", 1) + bytes([0])
            + struct.pack("<HH", 0, 0) + bytes([0])
            + struct.pack("<H", _enc_alt(op_alt)) + struct.pack("<I", ts) + b"\x00")


def encode_operator_id(op_id: str, version: int = 2) -> bytes:
    return bytes([MSG_OPERATOR_ID << 4 | version, 0]) + op_id.encode()[:20].ljust(20, b"\x00") + b"\x00" * 3


def encode_self_id(text: str, version: int = 2) -> bytes:
    return bytes([MSG_SELF_ID << 4 | version, 0]) + text.encode()[:23].ljust(23, b"\x00")


def encode_pack(messages: list[bytes], version: int = 2) -> bytes:
    return bytes([MSG_PACK << 4 | version, MESSAGE_SIZE, len(messages)]) + b"".join(messages)


def build_ble_service_data(message_or_pack: bytes, counter: int = 0) -> bytes:
    return bytes([APP_CODE_ODID, counter & 0xFF]) + message_or_pack


def build_beacon_vendor_ie(pack: bytes, counter: int = 0) -> bytes:
    return WIFI_BEACON_OUI + bytes([WIFI_BEACON_OUI_TYPE, counter & 0xFF]) + pack


def build_nan_action_frame(pack: bytes, counter: int = 0) -> bytes:
    info = bytes([counter & 0xFF]) + pack
    sda = NAN_SERVICE_ID + bytes([1, 0, 0x10, len(info)]) + info
    return (bytes([0x04, 0x09]) + WIFI_ALLIANCE_OUI + bytes([NAN_OUI_TYPE])
            + bytes([0x03]) + struct.pack("<H", len(sda)) + sda)
