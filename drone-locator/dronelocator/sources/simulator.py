"""Built-in demo / training scenario. Generates realistic over-the-air bytes
with the encoders and pushes them through the same decoders the radios use,
so it exercises the whole pipeline without any hardware.

Scenario (positions in metres east/north of the kit):

* **Drone A** – multirotor with Standard Remote ID over Bluetooth, DJI-style
  serial. Takes off beside its pilot; the pilot walks east from t=60 s to
  t=180 s (watch the pilot marker and the "pilot moved" alert).
* **Drone B** – DJI Mini SE broadcasting Wi-Fi DroneID with a home point.
* **Drone C** – FPV build broadcasting nothing. Three DF nodes take bearings
  on its ELRS controller; the pilot drives off at t=150 s and the RF fix
  follows.
* **Drone D** – fixed-wing with an add-on broadcast module over Wi-Fi NAN,
  reporting its take-off point as the operator location.
"""

from __future__ import annotations

import asyncio
import math
import random
import time

from .. import djiwifi, remoteid
from ..geo import LocalFrame
from ..ingest import observation_from_dji, observation_from_remoteid
from ..models import EmitterReport, SensorFix
from . import Emit, Source

TOWERS = {"tower-a": (-400.0, 300.0), "tower-b": (450.0, 250.0), "tower-c": (0.0, -450.0)}
SERIAL_A = "1581F5FKD22940C0B1A7"
SERIAL_D = "1596A3G7H2K9XQ1"
DJI_SN_B = "37QDK7G0021XYZ"


def _lerp(a, b, f):
    return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f


class SimulatorSource(Source):
    name = "simulator"

    def __init__(self, lat0: float = 39.7500, lon0: float = -105.0000, speed: float = 1.0,
                 period_s: float = 600.0, seed: int = 7):
        self.frame = LocalFrame(lat0, lon0)
        self.speed = speed
        self.period = period_s
        self.rng = random.Random(seed)
        self.counter = 0

    def ll(self, e: float, n: float) -> tuple[float, float]:
        return self.frame.to_latlon(e, n)

    # -- ground truth (exposed for tests) ----------------------------------------
    def pilot_a(self, t: float) -> tuple[float, float]:
        f = min(max((t - 60) / 120, 0.0), 1.0)
        return _lerp((-200.0, -150.0), (-56.0, -150.0), f)

    def pilot_c(self, t: float) -> tuple[float, float]:
        f = min(max((t - 150) / 60, 0.0), 1.0)
        return _lerp((-350.0, -350.0), (-170.0, -290.0), f)

    async def run(self, emit: Emit) -> None:
        t0 = time.time()
        while True:
            sim_t = ((time.time() - t0) * self.speed) % self.period
            self.step(sim_t, time.time(), emit)
            await asyncio.sleep(1.0)

    def step(self, t: float, now: float, emit: Emit) -> None:
        rng = self.rng
        self.counter = (self.counter + 1) & 0xFF
        lat, lon = self.ll(0, 0)
        emit(SensorFix("kit", lat, lon, now, 4.0, source="sim"))
        if int(t) % 10 == 0:
            for sid, (e, n) in TOWERS.items():
                la, lo = self.ll(e, n)
                emit(SensorFix(sid, la, lo, now, 2.0, source="sim"))

        # Drone A: Remote ID over BLE legacy, messages one per advert
        pe, pn = self.pilot_a(t)
        if t < 10:
            de, dn, h, status, spd, trk = pe + 3, pn + 3, 0.0, 1, 0.0, 0.0
        else:
            ang = (t - 10) * 8.0 / 120.0
            de, dn = -100 + 120 * math.cos(ang), 250 + 120 * math.sin(ang)
            h, status, spd = min(60.0, (t - 10) * 3), 2, 8.0
            trk = (math.degrees(math.atan2(-math.sin(ang), math.cos(ang))) + 360) % 360
        dla, dlo = self.ll(de, dn)
        pla, plo = self.ll(pe, pn)
        for msg in (remoteid.encode_basic_id(SERIAL_A, 1, 2),
                    remoteid.encode_location(dla, dlo, 1650 + h, h, spd, trk, 0.0, status),
                    remoteid.encode_system(pla, plo, 1, 1650.0, now),
                    remoteid.encode_operator_id("FA3-DEMO-0001")):
            sd = remoteid.build_ble_service_data(msg, self.counter)
            obs = observation_from_remoteid(remoteid.parse_ble_service_data(sd), "ble",
                                            mac="E4:5F:01:AA:10:01", rssi=-70 + rng.gauss(0, 3),
                                            sensor_id="kit", timestamp=now)
            if obs:
                emit(obs)

        # Drone B: DJI Wi-Fi DroneID (v1: home point, no pilot position)
        home_b = (350.0, -250.0)
        f = (t % 240) / 120.0
        f = f if f <= 1 else 2 - f
        be, bn = _lerp(home_b, (500.0, 200.0), f)
        bla, blo = self.ll(be, bn)
        hla, hlo = self.ll(*home_b)
        ie = djiwifi.build_vendor_ie(DJI_SN_B, bla, blo, hla, hlo, 70, alt=1700, height_m=45 * min(1, f * 5),
                                     v_north=3.0 if f < 1 else -3.0, seq=self.counter)
        rec = djiwifi.parse_vendor_ie(ie)
        if rec:
            emit(observation_from_dji(rec, "dji-wifi", mac="60:60:1F:12:34:56", rssi=-78 + rng.gauss(0, 3),
                                      ssid="DJI-Mini-SE-3C1A", channel=149, timestamp=now))

        # Drone C: no broadcast. DF nodes report bearings + RSSI on its controller.
        ce, cn = self.pilot_c(t)
        if int(t) % 2 == 0:
            for sid, (e, n) in TOWERS.items():
                true_b = (math.degrees(math.atan2(ce - e, cn - n)) + 360) % 360
                la, lo = self.ll(e, n)
                emit(EmitterReport("bearing", "2.4G-elrs-1", sid, la, lo, now,
                                   bearing_deg=(true_b + rng.gauss(0, 3.0)) % 360, sigma_deg=5.0,
                                   freq_mhz=2440.0, label="elrs"))
                dist = max(1.0, math.hypot(ce - e, cn - n))
                emit(EmitterReport("rssi", "2.4G-elrs-1", sid, la, lo, now,
                                   rssi=-30 - 27 * math.log10(dist) + rng.gauss(0, 2), freq_mhz=2440.0,
                                   label="elrs"))

        # Drone D: Wi-Fi NAN, broadcast module, operator location = take-off point
        to_d = (600.0, 500.0)
        ang = t / 40.0
        ee, en = 600 + 250 * math.cos(ang), 650 + 120 * math.sin(ang)
        ela, elo = self.ll(ee, en)
        tla, tlo = self.ll(*to_d)
        pack = remoteid.encode_pack([
            remoteid.encode_basic_id(SERIAL_D, 1, 1),
            remoteid.encode_location(ela, elo, 1720, 90, 18.0, (math.degrees(ang) + 90) % 360, 0.0, 2),
            remoteid.encode_system(tla, tlo, 0, 1630, now),
            remoteid.encode_self_id("Survey flight"),
        ])
        frame = remoteid.build_nan_action_frame(pack, self.counter)
        obs = observation_from_remoteid(remoteid.parse_nan_action_frame(frame), "wifi-nan",
                                        mac="02:1A:2B:3C:4D:5E", rssi=-84 + rng.gauss(0, 3), timestamp=now)
        if obs:
            emit(obs)
