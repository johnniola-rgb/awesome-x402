"""Command line entry point:  python -m dronelocator --help"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import secrets
import ssl
import sys
import time
from pathlib import Path

from aiohttp import web

from .identify import Identifier
from .server import App
from .tracker import Tracker


def _latlon(s: str) -> tuple[float, float]:
    lat, lon = (float(x) for x in s.split(","))
    return lat, lon


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="dronelocator", description="Passive drone, take-off point and pilot locator.")
    g = p.add_argument_group("receivers (all receive-only)")
    g.add_argument("--wifi", action="append", default=[], metavar="IFACE[:CH,CH..]",
                   help="monitor-mode Wi-Fi interface for Remote ID + DJI DroneID; repeatable. "
                        "Optional channel list, e.g. wlan1:6 (default: hop, favouring 6 and 149)")
    g.add_argument("--pcap", help="replay a capture file instead of a live interface")
    g.add_argument("--ble", action="store_true", help="scan Bluetooth for Remote ID")
    g.add_argument("--ble-adapter", help="Bluetooth adapter, e.g. hci1")
    g.add_argument("--serial", action="append", default=[], metavar="PORT[:BAUD]",
                   help="USB-serial receiver (ESP32/nRF) sending JSON lines; repeatable")
    g.add_argument("--udp", type=int, metavar="PORT", help="listen for JSON from remote nodes/DF units/SDR bridges")
    g.add_argument("--gpsd", nargs="?", const="127.0.0.1:2947", metavar="HOST:PORT", help="kit GPS via gpsd")
    g.add_argument("--position", type=_latlon, metavar="LAT,LON", help="fixed kit position if there is no GPS")
    g.add_argument("--simulate", action="store_true", help="run the built-in demo scenario")
    g.add_argument("--sim-center", type=_latlon, default=(39.75, -105.0), metavar="LAT,LON")

    s = p.add_argument_group("server")
    s.add_argument("--host", default="127.0.0.1", help="bind address; 0.0.0.0 to serve a tablet on the hotspot")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--token", help="access token (generated automatically when binding beyond localhost)")
    s.add_argument("--no-token", action="store_true", help="disable the access token (not recommended)")
    s.add_argument("--cert", help="TLS certificate (needed for the tablet compass/GPS in most browsers)")
    s.add_argument("--key", help="TLS private key")
    s.add_argument("--tiles", type=Path, help="directory of offline map tiles {z}/{x}/{y}.png")

    t = p.add_argument_group("tracking")
    t.add_argument("--refresh", type=float, default=1.0, help="seconds between refreshes (default 1)")
    t.add_argument("--window", type=float, default=120.0, help="seconds of RF reports used per fix")
    t.add_argument("--tau", type=float, default=40.0, help="recency time constant for moving pilots")
    t.add_argument("--geofence", type=float, default=500.0, help="alert when a drone is this close (m)")
    t.add_argument("--log-dir", type=Path, default=Path("logs"), help="JSON-lines evidence log directory")
    t.add_argument("--db", type=Path, help="alternative drone identification database (JSON)")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    sources = []
    if a.simulate:
        from .sources.simulator import SimulatorSource
        sources.append(SimulatorSource(*a.sim_center))
    if a.wifi or a.pcap:
        from .sources.wifi import WifiSource
        if a.pcap:
            sources.append(WifiSource(pcap=a.pcap))
        for spec in a.wifi:
            iface, _, chs = spec.partition(":")
            sources.append(WifiSource(iface, None, [int(c) for c in chs.split(",")] if chs else None))
    if a.ble:
        from .sources.ble import BleSource
        sources.append(BleSource(a.ble_adapter))
    from .sources.netsources import GpsdSource, SerialSource, UdpSource
    for spec in a.serial:
        port, baud = spec, "115200"
        head, _, tail = spec.rpartition(":")
        if head and tail.isdigit():
            port, baud = head, tail
        src = SerialSource(port, int(baud))
        src.name = f"serial:{port}"
        sources.append(src)
    try:
        loopback = ipaddress.ip_address(a.host).is_loopback
    except ValueError:
        loopback = a.host == "localhost"
    token = None if a.no_token else a.token
    if token is None and not a.no_token and not loopback:
        token = secrets.token_urlsafe(12)
    if a.udp:
        sources.append(UdpSource("0.0.0.0", a.udp, token))
    if a.gpsd:
        host, _, port = a.gpsd.partition(":")
        sources.append(GpsdSource(host, int(port or 2947)))
    if not sources:
        p.error("no receivers selected – try --simulate, --wifi IFACE, --ble, --serial PORT or --udp PORT")

    a.log_dir.mkdir(parents=True, exist_ok=True)
    log_path = a.log_dir / time.strftime("session-%Y%m%d-%H%M%S.jsonl")
    tracker = Tracker(Identifier(a.db) if a.db else Identifier(), log_path, a.geofence, a.window, a.tau)
    if a.position:
        from .models import SensorFix
        tracker.add_sensor_fix(SensorFix("kit", a.position[0], a.position[1], time.time(), source="fixed"))
        if a.gpsd:
            logging.warning("--position will be overwritten by gpsd once it has a fix")

    app = App(tracker, sources, a.refresh, token, a.tiles)
    ssl_ctx = None
    if a.cert:
        ssl_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ssl_ctx.load_cert_chain(a.cert, a.key)
    scheme = "https" if ssl_ctx else "http"
    shown = "localhost" if a.host in ("0.0.0.0", "::") else a.host
    url = f"{scheme}://{shown}:{a.port}/" + (f"?token={token}" if token else "")
    print(f"\n  Drone Locator running – open {url}\n  Evidence log: {log_path}\n", file=sys.stderr)
    if a.host in ("0.0.0.0", "::"):
        print("  From the tablet use this computer's hotspot/LAN address instead of localhost.\n", file=sys.stderr)
    web.run_app(app.build(), host=a.host, port=a.port, ssl_context=ssl_ctx, print=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
