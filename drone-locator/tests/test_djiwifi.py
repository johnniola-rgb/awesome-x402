import pytest

from dronelocator import djiwifi


def test_v1_home_point():
    ie = djiwifi.build_vendor_ie("37QDK7G0021XYZ", 39.751, -104.998, 39.7495, -104.9975, 70,
                                 alt=1700, height_m=45.5, v_north=3.0, v_east=4.0)
    rec = djiwifi.parse_vendor_ie(ie)
    assert rec["dji_version"] == 1
    assert rec["serial"] == "37QDK7G0021XYZ"
    assert rec["lat"] == pytest.approx(39.751, abs=1e-5)
    assert rec["lon"] == pytest.approx(-104.998, abs=1e-5)
    assert rec["home_lat"] == pytest.approx(39.7495, abs=1e-5)
    assert rec["home_lon"] == pytest.approx(-104.9975, abs=1e-5)
    assert rec["product_type"] == 70
    assert rec["height"] == pytest.approx(45.5)
    assert rec["speed"] == pytest.approx(5.0)
    assert rec["track"] == pytest.approx(53.13, abs=0.01)
    assert "operator_lat" not in rec


def test_v2_pilot_position():
    ie = djiwifi.build_vendor_ie("1581F4XYZ", 51.5, -0.12, 51.49, -0.11, 68, app_lat=51.4901, app_lon=-0.1102)
    rec = djiwifi.parse_vendor_ie(ie)
    assert rec["dji_version"] == 2
    assert rec["operator_lat"] == pytest.approx(51.4901, abs=1e-5)
    assert rec["operator_lon"] == pytest.approx(-0.1102, abs=1e-5)
    assert rec["home_lat"] == pytest.approx(51.49, abs=1e-5)
    assert rec["product_type"] == 68


def test_zero_coordinates_mean_unknown():
    rec = djiwifi.parse_vendor_ie(djiwifi.build_vendor_ie("SN", 0, 0, 0, 0, 16))
    assert rec["lat"] is None and rec["home_lat"] is None


def test_rejects_other_vendors_and_garbage():
    assert djiwifi.parse_vendor_ie(bytes.fromhex("0050F2") + b"\x00" * 80) is None
    assert djiwifi.parse_vendor_ie(djiwifi.DJI_OUI + b"\x58\x62\x13\x11" + b"\x00" * 80) is None
