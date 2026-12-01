"""Wi-Fi receiver: Remote ID (Beacon + NAN) and DJI Wi-Fi DroneID.

Needs a Wi-Fi adapter that supports **monitor mode** (see docs/HARDWARE.md)
and root / CAP_NET_RAW. Monitor mode is listen-only: the adapter does not
associate, probe or transmit, so the drone and its controller are unaffected.

Remote ID over Wi-Fi is usually on channel 6 (2.4 GHz) and/or 149 (5 GHz).
DJI Wi-Fi DroneID rides on the drone's own access-point channel, so the
default hop list also visits the common 2.4/5 GHz channels.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import threading
import time
from typing import Optional

from .. import djiwifi, remoteid
from ..ingest import observation_from_dji, observation_from_remoteid
from . import Emit, Source

log = logging.getLogger(__name__)

# Remote ID lives on 6 and 149, so they are revisited between every other
# channel (DJI Wi-Fi DroneID drones sit on their own AP channel). With one
# adapter, channel 6 is heard ~1/3 of the time; with two adapters, pin one to
# 6 and one to 149 (``--wifi wlan1:6 --wifi wlan2:149``) and hear everything.
_OTHER = [1, 11, 36, 40, 44, 48, 153, 157, 161, 165]
DEFAULT_CHANNELS = [ch for other in _OTHER for ch in (6, 149, other)]


def _freq_to_channel(freq: Optional[int]) -> Optional[int]:
    if not freq:
        return None
    if 2412 <= freq <= 2472:
        return (freq - 2407) // 5
    if freq == 2484:
        return 14
    if 5000 <= freq <= 5900:
        return (freq - 5000) // 5
    return None


def parse_packet(pkt, sensor_id: str = "kit"):
    """Return a list of Observations decoded from one scapy 802.11 packet."""
    from scapy.layers.dot11 import Dot11, Dot11Elt, RadioTap

    if not pkt.haslayer(Dot11):
        return []
    d = pkt[Dot11]
    rssi = channel = None
    if pkt.haslayer(RadioTap):
        rt = pkt[RadioTap]
        rssi = getattr(rt, "dBm_AntSignal", None)
        channel = _freq_to_channel(getattr(rt, "ChannelFrequency", None))
    mac = d.addr2
    ts = float(getattr(pkt, "time", time.time()))
    out = []

    if d.type == 0 and d.subtype in (5, 8):          # probe response / beacon
        ssid = None
        elt = pkt.getlayer(Dot11Elt)
        vendor = []
        while elt is not None and isinstance(elt, Dot11Elt):
            raw = bytes(elt)
            ln = raw[1] if len(raw) > 1 else 0
            body = raw[2:2 + ln]
            if elt.ID == 0:
                ssid = body.decode("utf-8", "replace") or None
            elif elt.ID == 221:
                vendor.append(body)
            elt = elt.payload.getlayer(Dot11Elt) if elt.payload else None
        for body in vendor:
            try:
                msgs = remoteid.parse_beacon_vendor_ie(body)
            except remoteid.RemoteIDError:
                msgs = []
            if msgs:
                obs = observation_from_remoteid(msgs, "wifi-beacon", mac=mac, rssi=rssi, sensor_id=sensor_id,
                                                ssid=ssid, channel=channel, timestamp=ts)
                if obs:
                    out.append(obs)
                continue
            rec = djiwifi.parse_vendor_ie(body)
            if rec:
                out.append(observation_from_dji(rec, "dji-wifi", mac=mac, rssi=rssi, sensor_id=sensor_id,
                                                ssid=ssid, channel=channel, timestamp=ts))
    elif d.type == 0 and d.subtype == 13:            # action frame (Wi-Fi NAN)
        try:
            msgs = remoteid.parse_nan_action_frame(bytes(d.payload))
        except remoteid.RemoteIDError:
            msgs = []
        obs = observation_from_remoteid(msgs, "wifi-nan", mac=mac, rssi=rssi, sensor_id=sensor_id,
                                        channel=channel, timestamp=ts)
        if obs:
            out.append(obs)
    return out


class WifiSource(Source):
    name = "wifi"

    def __init__(self, iface: Optional[str] = None, pcap: Optional[str] = None,
                 channels: Optional[list[int]] = None, dwell_s: float = 0.35, sensor_id: str = "kit"):
        if not iface and not pcap:
            raise ValueError("WifiSource needs an interface or a pcap file")
        self.iface, self.pcap = iface, pcap
        self.channels = channels or DEFAULT_CHANNELS
        self.dwell_s = dwell_s
        self.sensor_id = sensor_id
        self.name = f"wifi:{iface}" if iface else "wifi:pcap"
        self.frames = 0
        self.decoded = 0
        self._stop = threading.Event()

    def status(self) -> dict:
        return {"name": self.name, "iface": self.iface, "pcap": self.pcap, "frames": self.frames,
                "decoded": self.decoded}

    def _hop(self) -> None:
        i = 0
        while not self._stop.is_set():
            ch = self.channels[i % len(self.channels)]
            r = subprocess.run(["iw", "dev", self.iface, "set", "channel", str(ch)],
                               capture_output=True, text=True)
            if r.returncode != 0 and i < len(self.channels):
                log.debug("channel %s not settable on %s: %s", ch, self.iface, r.stderr.strip())
            i += 1
            self._stop.wait(self.dwell_s)

    async def run(self, emit: Emit) -> None:
        from scapy.all import AsyncSniffer, PcapReader  # imported lazily: optional dependency

        loop = asyncio.get_running_loop()

        def handle(pkt) -> None:
            self.frames += 1
            try:
                items = parse_packet(pkt, self.sensor_id)
            except Exception:  # malformed frames are normal on air
                log.debug("frame parse error", exc_info=True)
                return
            for it in items:
                self.decoded += 1
                loop.call_soon_threadsafe(emit, it)

        if self.pcap:
            def replay() -> None:
                with PcapReader(self.pcap) as rd:
                    for pkt in rd:
                        handle(pkt)
            await asyncio.to_thread(replay)
            log.info("pcap %s: %d frames, %d decoded", self.pcap, self.frames, self.decoded)
            return

        if len(self.channels) > 1:
            threading.Thread(target=self._hop, daemon=True, name="wifi-hop").start()
        else:
            subprocess.run(["iw", "dev", self.iface, "set", "channel", str(self.channels[0])])
        # No BPF filter: compiling one needs tcpdump installed. parse_packet
        # discards everything that is not a beacon / probe response / action frame.
        sniffer = AsyncSniffer(iface=self.iface, prn=handle, store=False)
        sniffer.start()
        log.info("Wi-Fi monitor on %s, channels %s", self.iface, self.channels)
        try:
            while True:
                await asyncio.sleep(1)
        finally:
            self._stop.set()
            sniffer.stop()
