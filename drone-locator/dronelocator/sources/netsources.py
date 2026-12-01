"""External receivers: USB serial (ESP32 / nRF boards), UDP (remote nodes,
SDR bridges, direction finders) and gpsd (the kit's own GPS)."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from typing import Optional

from ..ingest import parse_json_message, parse_lines
from ..models import SensorFix
from . import Emit, Source

log = logging.getLogger(__name__)


class SerialSource(Source):
    """One JSON object per line from a USB-serial receiver.

    Accepts the native schema in docs/SENSOR_PROTOCOL.md, ``{"type": "raw",
    ...}`` frames (hex payloads this program decodes itself), and decoded
    JSON from common open-source ESP32 Remote ID firmware (via aliases).
    """

    name = "serial"

    def __init__(self, port: str, baud: int = 115200, sensor_id: str = "kit"):
        self.port, self.baud, self.sensor_id = port, baud, sensor_id
        self.lines = 0
        self.decoded = 0

    def status(self) -> dict:
        return {"name": self.name, "port": self.port, "lines": self.lines, "decoded": self.decoded}

    async def run(self, emit: Emit) -> None:
        import serial  # pyserial

        loop = asyncio.get_running_loop()
        stop = threading.Event()

        def reader() -> None:
            while not stop.is_set():
                try:
                    with serial.Serial(self.port, self.baud, timeout=1) as ser:
                        log.info("serial receiver on %s", self.port)
                        while not stop.is_set():
                            raw = ser.readline()
                            if not raw:
                                continue
                            self.lines += 1
                            for it in parse_lines([raw.decode("utf-8", "replace")], self.sensor_id):
                                self.decoded += 1
                                loop.call_soon_threadsafe(emit, it)
                except serial.SerialException as e:
                    log.warning("serial %s: %s – retrying in 3 s", self.port, e)
                    stop.wait(3)

        t = threading.Thread(target=reader, daemon=True, name=f"serial-{self.port}")
        t.start()
        try:
            while True:
                await asyncio.sleep(1)
        finally:
            stop.set()


class UdpSource(Source):
    """JSON datagrams from remote sensor nodes (one or more objects per
    datagram, newline separated). If ``token`` is set, every object must carry
    a matching ``"token"`` field, so a stray device on the network cannot
    inject fake drones."""

    name = "udp"

    def __init__(self, host: str = "0.0.0.0", port: int = 4210, token: Optional[str] = None):
        self.host, self.port, self.token = host, port, token
        self.packets = 0
        self.decoded = 0
        self.rejected = 0

    def status(self) -> dict:
        return {"name": self.name, "port": self.port, "packets": self.packets, "decoded": self.decoded,
                "rejected": self.rejected}

    async def run(self, emit: Emit) -> None:
        src = self

        class Proto(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, addr) -> None:
                src.packets += 1
                for line in data.decode("utf-8", "replace").splitlines():
                    line = line.strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if src.token and msg.get("token") != src.token:
                        src.rejected += 1
                        continue
                    for it in parse_json_message(msg, default_sensor=f"udp:{addr[0]}"):
                        src.decoded += 1
                        emit(it)

        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(Proto, local_addr=(self.host, self.port))
        log.info("UDP sensor input on %s:%d", self.host, self.port)
        try:
            while True:
                await asyncio.sleep(3600)
        finally:
            transport.close()


class GpsdSource(Source):
    """Kit position from gpsd (USB GNSS receiver in the case)."""

    name = "gpsd"

    def __init__(self, host: str = "127.0.0.1", port: int = 2947, sensor_id: str = "kit"):
        self.host, self.port, self.sensor_id = host, port, sensor_id
        self.fixes = 0
        self.mode = 0

    def status(self) -> dict:
        return {"name": self.name, "fixes": self.fixes, "mode": self.mode}

    async def run(self, emit: Emit) -> None:
        while True:
            try:
                reader, writer = await asyncio.open_connection(self.host, self.port)
                writer.write(b'?WATCH={"enable":true,"json":true}\n')
                await writer.drain()
                log.info("gpsd connected")
                while True:
                    line = await reader.readline()
                    if not line:
                        break
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if msg.get("class") != "TPV":
                        continue
                    self.mode = msg.get("mode", 0)
                    if self.mode >= 2 and "lat" in msg and "lon" in msg:
                        self.fixes += 1
                        acc = max(msg.get("epx", 0) or 0, msg.get("epy", 0) or 0) or None
                        emit(SensorFix(self.sensor_id, msg["lat"], msg["lon"], time.time(), acc,
                                       msg.get("track"), source="gpsd"))
            except OSError as e:
                log.warning("gpsd %s:%d unavailable (%s); retrying", self.host, self.port, e)
            await asyncio.sleep(5)
