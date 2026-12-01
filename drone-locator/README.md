# Drone Locator

A passive, receive-only field tool that finds nearby drones, works out **what
they are**, **where they took off from** (their home point), and **where the
pilot is standing right now**. It refreshes every second, so the pilot marker
moves if the pilot moves. It runs on a small Linux computer in a travel case,
and you view it on any tablet's web browser.

It never transmits to, jams, connects to, or interferes with any aircraft or
controller. Every radio is used in listen-only mode (Wi-Fi monitor mode,
passive Bluetooth scanning, SDR receive).

![screenshot](docs/screenshot.jpg)

## What it does

| Capability | How |
|---|---|
| Detect drones | Decodes ASTM F3411 / EN 4709-002 **Remote ID** (Bluetooth 4 & 5 Long Range, Wi-Fi Beacon, Wi-Fi NAN) and **DJI DroneID** (Wi-Fi beacon models natively; OcuSync models through an SDR bridge) |
| Take-off / home point | DJI home point; Remote ID operator location when its type is *take-off*; otherwise the last ground position before the drone went airborne, or the first low-altitude sighting (labelled *inferred*) |
| Pilot location, live | Remote ID System message (*live* GNSS or *fixed* ground station), DJI DroneID v2 pilot-app GPS. Re-read on every broadcast. A "pilot moved" alert fires when the pilot travels more than 30 m. |
| Pilot location, no broadcast | **RF triangulation** of the controller's signal: bearings from direction-finding antennas at 2+ positions (fixed nodes, or one kit carried between spots), weighted least squares, outlier and back-bearing rejection, sliding time window so the fix follows a moving pilot. Signal-strength multilateration as a coarse fallback. |
| Drone type | DJI product code → exact model; CTA-2063-A serial manufacturer code; RF signature from DF units; Wi-Fi SSID; MAC OUI; Remote ID aircraft class. Shows a confidence score and the evidence behind it, and flags add-on broadcast modules. |
| Spoof check | When a broadcast pilot position and an RF fix both exist and disagree by more than 300 m, raises a critical alert |
| Alerts | New drone, drone inside the geofence radius, pilot moved, EMERGENCY status, spoof suspicion. Optional audible beep. |
| Evidence | Every decoded message, bearing and alert goes to a timestamped JSON-lines log. Per-drone KML (Google Earth) / GeoJSON export of drone path, pilot path, take-off point and pilot estimate. |
| Field UI | Map (online or **offline** tiles) and range-ring radar view. Day, dark and red night-vision themes. A bearing tool uses the tablet compass. The tablet's GPS can stand in as the kit position. |

### About "using radio towers to triangulate"

Cell towers can locate a phone only from the carrier's network records, which
only the carrier (or police with legal process) can get. A passive receiver
can't use them. What *does* work, and what this program implements, is the
same geometry with **your own receivers as the towers**:

* place 2–4 small direction-finding or receiver nodes at known spots around
  the area (`--udp` input, see [docs/SENSOR_PROTOCOL.md](docs/SENSOR_PROTOCOL.md)), or
* with a single kit, take a bearing, move 50–300 m sideways, take another.

The intersection of the bearings is the controller, and therefore the pilot.

## Quick start

```bash
cd drone-locator
python3 -m pip install -r requirements.txt
python3 -m dronelocator --simulate          # demo with 4 simulated drones, no hardware
# open http://localhost:8080/
```

The simulator plays out a 10-minute scenario. It includes a Remote ID drone
whose pilot walks off at t=60 s, a DJI Mini SE with a home point, an FPV drone
that broadcasts nothing (located by three DF nodes, and its pilot drives away
at t=150 s), and a fixed-wing with an add-on broadcast module.

### In the field

```bash
sudo scripts/setup_monitor.sh wlan1 6       # adapter 1 -> monitor mode, channel 6
sudo scripts/setup_monitor.sh wlan2 149     # adapter 2 -> monitor mode, channel 149
scripts/make_cert.sh                        # once: self-signed cert so the tablet allows GPS/compass

sudo python3 -m dronelocator \
    --wifi wlan1:6 --wifi wlan2:149 \
    --ble \
    --serial /dev/ttyACM0 \
    --gpsd \
    --udp 4210 \
    --host 0.0.0.0 --cert certs/cert.pem --key certs/key.pem
```

The program prints a URL containing an access token. Open it on the tablet
using the case computer's hotspot address, e.g. `https://10.42.0.1:8080/?token=...`.
Accept the self-signed certificate once.

Options worth knowing:

| Option | Purpose |
|---|---|
| `--wifi IFACE[:CH,..]` | monitor-mode adapter (repeatable). Without channels it hops, favouring 6 and 149 |
| `--ble` | passive Bluetooth Remote ID scan |
| `--serial PORT` | ESP32 / nRF receiver (Bluetooth 5 Long Range, extra Wi-Fi) sending JSON lines |
| `--udp PORT` | remote nodes, DF units, SDR DroneID bridge |
| `--gpsd` / `--position LAT,LON` | kit position |
| `--pcap FILE` | analyse a capture afterwards |
| `--tiles DIR` | offline map tiles `{z}/{x}/{y}.png` (download them before the trip) |
| `--refresh`, `--window`, `--tau` | refresh period; RF report window; recency weighting for moving pilots |
| `--geofence M` | alert radius around the kit |

## Taking bearings by hand (no DF hardware)

1. Turn on **Tablet GPS** (or have the kit GPS running).
2. Sweep a directional 2.4 GHz or 5.8 GHz antenna, connected to any signal-strength
   meter, until the controller's signal peaks.
3. Lay the tablet along the antenna and press **Use compass** (or type the bearing
   from a hand compass), then **Record bearing**. If the drone is in the list, pick
   it in *Belongs to* so the fix becomes that drone's pilot position.
4. Move 50 m or more sideways and repeat. Two bearings give a fix; three or more
   give an error ellipse you can trust. Keep taking bearings: old ones age out of
   the window, so the fix follows the pilot if they move.

## How it fits together

```
 radios (receive-only)                 dronelocator (Python, asyncio)               tablet browser
 ─────────────────────                 ──────────────────────────────               ──────────────
 Wi-Fi monitor ×2 ─ scapy ─┐
 Bluetooth (passive) bleak ┤  decode   ┌────────────┐   tick 1 Hz  ┌──────────┐  WebSocket  map / radar
 ESP32 / nRF   ─ serial ───┼─────────► │  Tracker   │ ───────────► │ snapshot │ ──────────► drone cards
 DF nodes / SDR ─ UDP ─────┤           │  tracks    │              └──────────┘             bearing tool
 gpsd ─────────────────────┘           │  emitters ─┼─ triangulate                ◄─────── tablet GPS,
                                       │  identify  │                                       manual bearings
                                       └─────┬──────┘
                                             └── evidence log (JSONL), KML/GeoJSON export
```

| File | Role |
|---|---|
| `dronelocator/remoteid.py` | ASTM F3411 decoder: messages, message packs, BLE / Beacon / NAN transports |
| `dronelocator/djiwifi.py` | DJI DroneID flight records (v1 home point, v2 pilot position) |
| `dronelocator/triangulate.py` | bearing least squares, error ellipse, RSSI multilateration, moving-emitter window |
| `dronelocator/tracker.py` | fuses everything into tracks: home point, pilot estimate, alerts, exports |
| `dronelocator/identify.py` + `data/drone_db.json` | make/model inference (the database is editable) |
| `dronelocator/ingest.py` | JSON/serial/UDP parsing with field aliases for third-party receivers |
| `dronelocator/sources/` | Wi-Fi, Bluetooth, serial, UDP, gpsd, simulator |
| `dronelocator/server.py`, `web/static/` | aiohttp server and tablet UI (Leaflet bundled for offline use) |

## Tests

```bash
python3 -m pytest -q
```

55 tests. They cover byte-level Remote ID decoding on all three transports
(built from the opendroneid reference layouts), DJI records, real 802.11
frames built with scapy and pcap replay, and triangulation accuracy under
noise, including a check that the reported error is honest. They also cover a
moving pilot, outlier rejection, track merging (DJI DroneID ↔ Remote ID),
spoof detection, the HTTP/WebSocket API with token auth, and a full 280-second
simulated scenario.

## Limits you should know

* **Not yet field-validated.** Everything is tested against frames built to the
  published layouts, not against live aircraft. Before relying on it, test with a
  drone you control and compare against its app. DJI DroneID layouts come from
  reverse engineering and can change with firmware.
* Remote ID gives the pilot position only if the drone is compliant and not
  tampered with. Broadcast data can be spoofed (hence the RF cross-check).
* Range: Bluetooth 4 typically reaches a few hundred metres, Bluetooth 5 Long
  Range and Wi-Fi about 1–3 km with good antennas. Controllers transmit far less
  power than drones and are much harder to hear at range.
* RF triangulation needs the controller to be transmitting and a DF antenna.
  Accuracy depends on bearing quality and crossing angle: expect tens of metres
  with good geometry. Signal-strength fixes are coarse (100 m or more).
* A drone flying a pre-programmed mission with its radio link off emits nothing
  to find. Detecting it needs radar, optical/thermal or acoustic sensors. See
  [docs/RESEARCH.md](docs/RESEARCH.md).

## Legal and safe use

Read [docs/RESEARCH.md § Legal](docs/RESEARCH.md#legal-and-regulatory) before you
deploy. In short: receiving broadcast Remote ID is what it was designed for.
Jamming, spoofing or taking control of a drone is a federal crime in the US
unless you are a specifically authorised agency. Detection systems that touch
other signals can raise wiretap and pen-register questions, so get a legal
review for operational use. Don't confront pilots. Give locations to law
enforcement. The logs record where people were: protect them and set a
retention period.
