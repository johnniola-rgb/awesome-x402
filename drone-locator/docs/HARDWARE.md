# Travel-case kit

The goal: one carry-on-size hard case that opens and is detecting in under
five minutes, with every radio receive-only. Prices are rough 2026 street
prices in USD, as a guide only. Check chipset support before you buy: adapter
revisions change.

## Core kit: Remote ID, DJI Wi-Fi DroneID, pilot location (~$600–900)

| Item | Why | Examples / notes | ≈ Cost |
|---|---|---|---|
| Hard case, carry-on size | Airline carry-on, waterproof | Pelican 1510 / Nanuk 935 or similar, with pick-and-pluck or custom foam. Add 2–4 bulkhead SMA pass-throughs so antennas mount outside with the lid shut. | 150–250 |
| Compute | Runs `dronelocator`, hosts the Wi-Fi hotspot for the tablet | Raspberry Pi 5 (8 GB) with active cooler and NVMe or a good SD card. Any small x86 Linux PC also works. Linux is required for Wi-Fi monitor mode. | 100–180 |
| Wi-Fi adapter ×2, monitor mode | One fixed on ch 6, one on ch 149: hears all Wi-Fi Remote ID without hopping gaps | Chipsets with solid in-kernel monitor support: **MediaTek MT7612U** (e.g. Alfa AWUS036ACM) or **MT7921AU** (e.g. Alfa AWUS036AXML). Avoid Realtek adapters that need out-of-tree drivers. | 2 × 40–70 |
| Bluetooth 5 Long Range receiver | Most Standard Remote ID drones broadcast BT5 Coded PHY, which most tablets and Pis can't receive | ESP32-S3 or ESP32-C3 dev board with Remote ID receiver firmware that prints JSON over USB serial (several open-source projects exist). Connect with `--serial`. Unknown JSON fields can be mapped in `ingest.py`. | 10–25 |
| GNSS receiver | Kit position for range/bearing and for every bearing you record | u-blox M8/M9/M10 USB receiver, run through `gpsd` | 20–60 |
| Tablet | The display. Only needs a browser. | Any Android, iPad or Windows tablet. A rugged, sunlight-readable model with GPS and a magnetometer (compass) is best, e.g. a Samsung Galaxy Tab Active series. | 300–700 |
| Power | 4–8 h runtime, airline-legal | USB-C PD power bank, **≤ 100 Wh** (≈ 27,000 mAh at 3.7 V) so it can fly as carry-on without airline approval. Pi 5 needs a 5 V / 5 A PD source; use a PD trigger cable or a Pi-specific UPS HAT. | 60–150 |
| Antennas | Range | 2 × dual-band 2.4/5.8 GHz omni (5–8 dBi) on SMA cables through the bulkheads; a short telescoping mast or tripod lifts them above people and cars (the biggest single range gain). | 40–100 |

Software on the Pi: Raspberry Pi OS / Debian. Then install `iw`,
`gpsd`, Python 3.10+, and `pip install -r requirements.txt`. Set up a
NetworkManager hotspot on the onboard Wi-Fi so the tablet can join. Use
`scripts/setup_monitor.sh` for the adapters.

## Add-on A: DJI OcuSync DroneID (~$500–1,000)

Most DJI drones since the Mavic 2 send DroneID over OcuSync, not Wi-Fi. That
needs a software-defined radio:

* **AntSDR E200** (Analog Devices AD9361-based) with the open DJI DroneID
  firmware. Decoding runs on the SDR's own ARM core, which outputs decoded
  serial number, drone position, home point and pilot (app) position.
* A small bridge forwards each decoded message to `--udp` as JSON. Field
  names such as `serial_number`, `app_lat`, `home_lat` and `device_type` are
  recognised automatically; see [SENSOR_PROTOCOL.md](SENSOR_PROTOCOL.md).
* Ready-built alternative: the **WarDragon** kits (DragonOS-based) bundle an
  AntSDR, ESP32 receivers and decoders. Their JSON output can be bridged the
  same way.

## Add-on B: locating pilots who broadcast nothing

| Approach | Hardware | Notes |
|---|---|---|
| **Manual DF** (cheapest) | 2.4 GHz and 5.8 GHz directional panel or Yagi antenna (~$30–80 each), plus a receiver that shows signal strength: a spare monitor-mode adapter with any RSSI display, or a handheld spectrum analyser | Use the UI's bearing tool and the tablet compass. Walk the bearings. |
| **Coherent SDR DF** | KrakenSDR (5-channel coherent RTL-SDR) | Covers roughly 24–1766 MHz, so it suits **433/868/915 MHz long-range control links** (Crossfire, ELRS 900, many FPV and DIY builds), not 2.4/5.8 GHz. Its DoA software outputs bearings; forward them to `--udp`. |
| **Fixed nodes ("your own towers")** | 2–4 × (Pi Zero 2 W / Pi 4 + monitor-mode adapter or ESP32 + GPS + LTE or mesh link) | Place at surveyed points around the site. Each node sends `rssi` reports (coarse) or, with a DF antenna, `bearing` reports. This is the practical replacement for "triangulating from towers". |
| **Commercial DF sensors** | Passive RF detectors with line-of-bearing, e.g. Dedrone RF-360 / DedronePortable, R&S ARDRONIS, DroneShield RfRecon, Aaronia AARTOS | Expensive, but give calibrated bearings and protocol classification. If the vendor has an API, a bridge can feed their bearings into this program. |

Tips for DF accuracy: take bearings in open ground (buildings reflect
2.4 GHz), keep the crossing angle between 40° and 140°, and record from 3 or
more spots. Use the antenna-offset field to calibrate the tablet compass
against a known transmitter.

## Add-on C: drones that emit nothing

Autonomous drones flying with the radio link off can only be detected with
non-RF sensors: compact 3D radar (e.g. Echodyne EchoGuard-class), EO/IR
cameras with tracking, or acoustic arrays. None of these locate the pilot.
At best they show where the drone came from early in its flight.

## Suggested case layout

```
┌──────────────────── lid: tablet in a foam pocket, antenna cables, mast ───────────────────┐
│ [power bank]  [Pi 5 + fan]  [USB hub]   [Wi-Fi #1] [Wi-Fi #2]  [ESP32]  [GNSS puck]        │
│     └── short USB-C/USB-A leads, everything velcroed; vent holes over the Pi               │
│ bulkheads: SMA ×4 (2 × Wi-Fi, ESP32, spare)  ·  USB-C charge port  ·  power switch          │
└──────────────────────────────────────────────────────────────────────────────────────────┘
```
