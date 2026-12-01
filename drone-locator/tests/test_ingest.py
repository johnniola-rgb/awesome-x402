import pytest

from dronelocator import djiwifi, remoteid as r
from dronelocator.ingest import parse_json_message, parse_lines
from dronelocator.models import EmitterReport, Observation, SensorFix


def test_native_bearing_rssi_sensor():
    b, = parse_json_message({"type": "bearing", "emitter_id": "c1", "sensor_id": "tower-a", "sensor_lat": 39.7,
                             "sensor_lon": -105, "bearing_deg": 45, "sigma_deg": 4, "label": "ocusync",
                             "timestamp": 1_700_000_000_000})
    assert isinstance(b, EmitterReport) and b.bearing_deg == 45 and b.timestamp == 1_700_000_000
    s, = parse_json_message({"type": "sensor", "sensor_id": "n1", "lat": 39.7, "lon": -105})
    assert isinstance(s, SensorFix)
    assert parse_json_message({"type": "bearing", "sensor_lat": 1, "sensor_lon": 1}) == []


def test_flat_decoded_json_with_aliases():
    o, = parse_json_message({"serial_number": "1581F5FKD22940C0B1A7", "latitude": 39.75, "longitude": -105.0,
                             "pilot_lat": 39.74, "pilot_lon": -105.01, "height_agl": 50, "rssi": -70,
                             "mac": "aa:bb:cc:dd:ee:ff"})
    assert isinstance(o, Observation)
    assert o.uas_id.startswith("1581F") and o.lat == 39.75 and o.operator_lat == 39.74
    assert o.operator_loc_type == "live" and o.height == 50 and o.id_type == "serial"


def test_nested_receiver_json_does_not_confuse_pilot_and_drone():
    msg = [{"System Message": {"latitude": 39.70, "longitude": -105.10, "operator_location_type": "Takeoff"}},
           {"Basic ID": {"id": "1581F5FKD22940C0B1A7", "id_type": "Serial Number (ANSI/CTA-2063-A)"}},
           {"Location/Vector Message": {"latitude": 39.75, "longitude": -105.0, "speed": 5}}]
    o, = parse_json_message({"type": "odid", "messages": msg})
    assert o.lat == 39.75 and o.operator_lat == 39.70 and o.operator_loc_type == "takeoff"


def test_dji_bridge_json():
    o, = parse_json_message({"type": "dji", "serial_number": "37QDK7G0021XYZ", "device_type": "Mini 3",
                             "latitude": 1.0, "longitude": 2.0, "app_lat": 1.01, "app_lon": 2.01,
                             "home_lat": 1.02, "home_lon": 2.02})
    assert o.source == "dji-ocusync" and o.extra["dji_serial"] == "37QDK7G0021XYZ"
    assert o.product_name == "Mini 3" and o.operator_loc_type == "app" and o.home_lat == 1.02


def test_raw_frames_from_external_receiver():
    pack = r.encode_pack([r.encode_basic_id("SN1"), r.encode_location(1, 2)])
    out = parse_lines([
        '{"type":"raw","transport":"wifi_beacon","payload_hex":"%s","mac":"02:00:00:00:00:09","rssi":-60}'
        % r.build_beacon_vendor_ie(pack).hex(),
        '{"type":"raw","transport":"ble","payload_hex":"%s"}' % r.build_ble_service_data(pack).hex(),
        '{"type":"raw","transport":"dji_ie","payload_hex":"%s"}'
        % djiwifi.build_vendor_ie("SN2", 1, 2, 1, 2, 16).hex(),
        "garbage", '{"type":"raw","transport":"ble","payload_hex":"zz"}',
    ])
    assert [o.source for o in out] == ["wifi-beacon", "ble", "dji-wifi"]
    assert out[0].uas_id == "SN1" and out[0].rssi == -60
