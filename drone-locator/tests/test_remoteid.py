import pytest

from dronelocator import remoteid as r


def test_basic_id_roundtrip():
    m = r.decode_message(r.encode_basic_id("1581F5FKD22940C0B1A7", 1, 2))
    assert m == {"type": "basic_id", "version": 2, "id_type": "serial",
                 "ua_type": "Helicopter or multirotor", "uas_id": "1581F5FKD22940C0B1A7"}


def test_basic_id_byte_layout():
    # header 0x02 = type 0 / version 2 ; byte1 = id_type<<4 | ua_type
    raw = r.encode_basic_id("ABC", 1, 2)
    assert raw[0] == 0x02 and raw[1] == 0x12 and raw[2:5] == b"ABC" and len(raw) == 25


@pytest.mark.parametrize("track,speed", [(0, 0.0), (90, 10.0), (181, 12.5), (359, 70.0), (270, 150.0)])
def test_location_roundtrip(track, speed):
    raw = r.encode_location(39.7501234, -105.0004321, 1650.5, 60.0, speed, track, -2.5, 2)
    m = r.decode_message(raw)
    assert m["type"] == "location"
    assert m["lat"] == pytest.approx(39.7501234, abs=1e-7)
    assert m["lon"] == pytest.approx(-105.0004321, abs=1e-7)
    assert m["alt_geo"] == pytest.approx(1650.5)
    assert m["height"] == pytest.approx(60.0)
    assert m["track"] == track
    assert m["speed"] == pytest.approx(speed, abs=0.75)
    assert m["vspeed"] == pytest.approx(-2.5)
    assert m["status"] == "airborne"
    assert m["h_accuracy_m"] == 10


def test_location_flag_bits():
    raw = bytearray(r.encode_location(0.1, 0.1, track=200, speed=100))
    assert raw[1] & 0x02          # east/west bit: direction >= 180
    assert raw[1] & 0x01          # speed multiplier
    assert raw[2] == 20


def test_location_invalid_values():
    raw = bytearray(r.encode_location(1, 1))
    raw[13:19] = b"\x00" * 6       # altitudes encoded 0 == -1000 m == unknown
    raw[1] |= 0x02
    raw[2] = 181                  # 361 == unknown direction
    m = r.decode_message(bytes(raw))
    assert m["alt_geo"] is None and m["height"] is None and m["track"] is None


@pytest.mark.parametrize("code,name", [(0, "takeoff"), (1, "live"), (2, "fixed")])
def test_system_operator_location(code, name):
    m = r.decode_message(r.encode_system(39.74, -105.01, code, 1600.0, 1_700_000_000))
    assert m["operator_loc_type"] == name
    assert m["operator_lat"] == pytest.approx(39.74)
    assert m["operator_lon"] == pytest.approx(-105.01)
    assert m["operator_alt"] == pytest.approx(1600.0)
    assert m["timestamp"] == 1_700_000_000


def test_pack_over_all_transports():
    pack = r.encode_pack([r.encode_basic_id("SN123", 1, 2), r.encode_location(1.5, 2.5, 100, 20),
                          r.encode_system(1.4, 2.4, 1), r.encode_operator_id("OP-1"),
                          r.encode_self_id("hello")])
    for msgs in (r.parse_ble_service_data(r.build_ble_service_data(pack, 3)),
                 r.parse_beacon_vendor_ie(r.build_beacon_vendor_ie(pack, 4)),
                 r.parse_nan_action_frame(r.build_nan_action_frame(pack, 5))):
        merged = r.merge_messages(msgs)
        assert merged["uas_id"] == "SN123"
        assert merged["lat"] == pytest.approx(1.5)
        assert merged["operator_loc_type"] == "live"
        assert merged["operator_id"] == "OP-1"
        assert merged["self_id"] == "hello"


def test_ble_raw_advertisement():
    sd = r.build_ble_service_data(r.encode_basic_id("XYZ"), 9)
    ad = bytes([3 + len(sd), 0x16, 0xFA, 0xFF]) + sd
    flags = bytes([2, 0x01, 0x06])
    assert r.parse_ble_advertisement(flags + ad)[0]["uas_id"] == "XYZ"


def test_rejects_foreign_payloads():
    assert r.parse_ble_service_data(b"\x0c\x00" + b"\x00" * 25) == []
    assert r.parse_beacon_vendor_ie(bytes.fromhex("0050F2") + b"\x0d\x00" + b"\x00" * 25) == []
    assert r.parse_nan_action_frame(b"\x04\x09\x50\x6f\x9a\x13") == []
    with pytest.raises(r.RemoteIDError):
        r.decode_pack(bytes([0xF2, 25, 3]) + b"\x00" * 30)


def test_nan_with_optional_fields():
    """Service-control bits for matching filter / SRF must be skipped correctly."""
    pack = r.encode_pack([r.encode_basic_id("NANSN")])
    info = b"\x01" + pack
    sda = r.NAN_SERVICE_ID + bytes([1, 0, 0x10 | 0x04 | 0x08]) + b"\x02ab" + b"\x01c" + bytes([len(info)]) + info
    frame = b"\x04\x09" + r.WIFI_ALLIANCE_OUI + b"\x13" + b"\x02\x01\x00\x00" + b"\x03" + len(sda).to_bytes(2, "little") + sda
    assert r.parse_nan_action_frame(frame)[0]["uas_id"] == "NANSN"
