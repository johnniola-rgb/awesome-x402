import pytest

scapy = pytest.importorskip("scapy.all")
from scapy.layers.dot11 import Dot11, Dot11Beacon, Dot11Elt, RadioTap  # noqa: E402

from dronelocator import djiwifi, remoteid as r  # noqa: E402
from dronelocator.sources.wifi import parse_packet  # noqa: E402


def beacon(ssid, vendor_body, mac="60:60:1f:12:34:56"):
    return (RadioTap(present="dBm_AntSignal+Channel", dBm_AntSignal=-61, ChannelFrequency=2437, ChannelFlags=0x00a0)
            / Dot11(type=0, subtype=8, addr1="ff:ff:ff:ff:ff:ff", addr2=mac, addr3=mac)
            / Dot11Beacon(cap=0x0411)
            / Dot11Elt(ID=0, info=ssid.encode())
            / Dot11Elt(ID=221, info=vendor_body))


def roundtrip(pkt):
    return RadioTap(bytes(pkt))  # force a real parse, as off the air


def test_remote_id_beacon_frame():
    pack = r.encode_pack([r.encode_basic_id("1581F5FKD22940C0B1A7"), r.encode_location(39.75, -105.0, 1700, 50)])
    obs, = parse_packet(roundtrip(beacon("RID-1581F5FKD22940C0B1A7", r.build_beacon_vendor_ie(pack))))
    assert obs.source == "wifi-beacon" and obs.uas_id == "1581F5FKD22940C0B1A7"
    assert obs.rssi == -61 and obs.channel == 6 and obs.ssid.startswith("RID-")


def test_dji_droneid_beacon_frame():
    ie = djiwifi.build_vendor_ie("37QDK7G0021XYZ", 39.75, -105.0, 39.749, -105.001, 70)
    obs, = parse_packet(roundtrip(beacon("DJI-Mini", ie)))
    assert obs.source == "dji-wifi" and obs.product_type == 70 and obs.home_lat == pytest.approx(39.749, abs=1e-5)


def test_nan_action_frame():
    pack = r.encode_pack([r.encode_basic_id("NAN-SN"), r.encode_system(39.7, -105.0, 1)])
    pkt = (RadioTap() / Dot11(type=0, subtype=13, addr1="51:6f:9a:01:00:00", addr2="02:11:22:33:44:55",
                              addr3="51:6f:9a:01:00:00") / r.build_nan_action_frame(pack))
    obs, = parse_packet(roundtrip(pkt))
    assert obs.source == "wifi-nan" and obs.uas_id == "NAN-SN" and obs.operator_loc_type == "live"


def test_ordinary_beacon_ignored():
    pkt = beacon("HomeWiFi", bytes.fromhex("0050f204") + b"\x10" * 10, mac="00:11:22:33:44:55")
    assert parse_packet(roundtrip(pkt)) == []


def test_pcap_replay(tmp_path):
    import asyncio
    from scapy.utils import wrpcap
    from dronelocator.sources.wifi import WifiSource
    pack = r.encode_pack([r.encode_basic_id("PCAPSN")])
    path = tmp_path / "c.pcap"
    wrpcap(str(path), [beacon("x", r.build_beacon_vendor_ie(pack))] * 3)
    got = []

    async def go():
        await WifiSource(pcap=str(path)).run(got.append)
        await asyncio.sleep(0)
    asyncio.run(go())
    assert len(got) == 3 and got[0].uas_id == "PCAPSN"
