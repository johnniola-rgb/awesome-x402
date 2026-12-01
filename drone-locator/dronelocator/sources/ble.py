"""Bluetooth receiver for Remote ID (service data UUID 0xFFFA).

Scans **passively** where the OS allows it (Linux/BlueZ with an or-pattern
filter, Windows): the adapter only listens and never sends scan requests to
the drone. macOS has no passive mode; there the OS's active scan sends a
standard scan request, which does not affect flight.

Bluetooth 5 Long Range (Coded PHY) needs a controller and stack that do
extended scanning on Coded PHY. Most laptop/tablet radios don't. For that,
use an ESP32-S3/C3 or nRF52840 receiver feeding the serial input (see
docs/HARDWARE.md). Range on Coded PHY is several times that of legacy
advertising.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from .. import remoteid
from ..ingest import observation_from_remoteid
from . import Emit, Source

log = logging.getLogger(__name__)


class BleSource(Source):
    name = "ble"

    def __init__(self, adapter: str | None = None, sensor_id: str = "kit", passive: bool = True):
        self.adapter = adapter
        self.sensor_id = sensor_id
        self.passive = passive
        self.adverts = 0
        self.decoded = 0

    def status(self) -> dict:
        return {"name": self.name, "adapter": self.adapter, "adverts": self.adverts, "decoded": self.decoded}

    async def run(self, emit: Emit) -> None:
        from bleak import BleakScanner

        def on_adv(device, adv) -> None:
            data = adv.service_data.get(remoteid.BLE_SERVICE_UUID)
            if not data:
                return
            self.adverts += 1
            try:
                msgs = remoteid.parse_ble_service_data(bytes(data))
            except remoteid.RemoteIDError:
                return
            obs = observation_from_remoteid(msgs, "ble", mac=device.address, rssi=adv.rssi,
                                            sensor_id=self.sensor_id)
            if obs:
                self.decoded += 1
                emit(obs)

        bluez: dict = {"adapter": self.adapter} if self.adapter else {}
        mode = "active"
        if self.passive and sys.platform.startswith("linux"):
            from bleak.assigned_numbers import AdvertisementDataType
            # BlueZ only scans passively through an advertisement monitor, which
            # needs a pattern: match the 0xFFFA service-data AD structure.
            bluez["or_patterns"] = [(0, AdvertisementDataType.SERVICE_DATA_UUID16, b"\xfa\xff")]
            mode = "passive"
        elif self.passive and sys.platform == "win32":
            mode = "passive"
        try:
            scanner = BleakScanner(on_adv, scanning_mode=mode, bluez=bluez)
            await scanner.start()
        except Exception as e:  # e.g. BlueZ without experimental advertisement-monitor support
            log.warning("passive BLE scan unavailable (%s); using the OS default scan", e)
            mode = "active"
            scanner = BleakScanner(on_adv, bluez={k: v for k, v in bluez.items() if k == "adapter"})
            await scanner.start()
        log.info("BLE Remote ID scan running (%s)", mode)
        try:
            while True:
                await asyncio.sleep(1)
        finally:
            await scanner.stop()
