"""Data types passed from sensors into the tracker.

Every sensor (Wi-Fi, Bluetooth, SDR bridge, remote node, simulator) produces
one of three things:

* ``Observation``  – a decoded identification broadcast from a drone
  (Remote ID or DJI DroneID). Any field may be missing.
* ``EmitterReport`` – a raw RF measurement of a transmitter that is *not*
  telling us where it is: a line of bearing from a direction-finding antenna,
  or a signal strength reading from a node at a known position. These are what
  the triangulation engine uses to find a controller that broadcasts nothing.
* ``SensorFix``     – the position (and optionally heading) of one of our own
  sensors: the kit's GPS, the tablet's GPS, or a fixed node.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any, Optional


@dataclass
class Observation:
    source: str                       # wifi-beacon | wifi-nan | ble | dji-wifi | dji-ocusync | json | sim
    sensor_id: str = "local"
    timestamp: float = field(default_factory=time.time)

    mac: Optional[str] = None         # transmitter address, when the transport has one
    rssi: Optional[float] = None      # dBm at the receiving sensor
    ssid: Optional[str] = None
    channel: Optional[int] = None

    # Identity
    uas_id: Optional[str] = None      # serial number / registration / session id
    id_type: Optional[str] = None     # serial | caa | utm | session
    ua_type: Optional[str] = None     # e.g. "Helicopter or multirotor"
    operator_id: Optional[str] = None
    self_id: Optional[str] = None
    product_type: Optional[int] = None  # DJI product type code
    product_name: Optional[str] = None  # model string supplied by a decoder, if any

    # Aircraft state
    lat: Optional[float] = None
    lon: Optional[float] = None
    alt_geo: Optional[float] = None   # metres WGS-84
    alt_baro: Optional[float] = None
    height: Optional[float] = None    # metres above takeoff (or ground, see height_ref)
    height_ref: Optional[str] = None
    speed: Optional[float] = None     # m/s horizontal
    vspeed: Optional[float] = None    # m/s, up positive
    track: Optional[float] = None     # degrees true
    status: Optional[str] = None      # ground | airborne | emergency | ...
    h_accuracy_m: Optional[float] = None

    # Where the pilot is / where it took off
    operator_lat: Optional[float] = None
    operator_lon: Optional[float] = None
    operator_alt: Optional[float] = None
    operator_loc_type: Optional[str] = None   # takeoff | live | fixed | app
    home_lat: Optional[float] = None
    home_lon: Optional[float] = None

    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None and v != {}}


@dataclass
class EmitterReport:
    """A raw measurement of an RF emitter (usually a controller or video link).

    ``kind`` is ``"bearing"`` (needs ``bearing_deg``) or ``"rssi"`` (needs
    ``rssi``). ``emitter_id`` groups reports of the same transmitter; a DF unit
    typically labels it by band/protocol (e.g. ``"2.4G-ocusync-a"``) or, if it
    can be tied to a decoded drone, by that drone's MAC or serial.
    """

    kind: str
    emitter_id: str
    sensor_id: str
    sensor_lat: float
    sensor_lon: float
    timestamp: float = field(default_factory=time.time)
    bearing_deg: Optional[float] = None
    sigma_deg: float = 8.0            # 1-sigma bearing error of the DF antenna
    rssi: Optional[float] = None
    freq_mhz: Optional[float] = None
    label: Optional[str] = None       # protocol / signature guess from the DF unit
    track_hint: Optional[str] = None  # MAC/serial of the drone this controller belongs to

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass
class SensorFix:
    sensor_id: str
    lat: float
    lon: float
    timestamp: float = field(default_factory=time.time)
    accuracy_m: Optional[float] = None
    heading_deg: Optional[float] = None
    source: str = "gps"

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}
