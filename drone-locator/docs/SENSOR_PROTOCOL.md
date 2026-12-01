# Sensor protocol

External receivers talk to `dronelocator` with **one JSON object per line**:

* over **USB serial** (`--serial /dev/ttyACM0[:baud]`),
* over **UDP** (`--udp 4210`). One or more lines per datagram. When the server
  has an access token, each object must include `"token": "<token>"`.
* over **HTTP** (`POST /api/ingest`). Body is JSON lines. Send the token as the
  `X-Token` header.

`timestamp` is optional: Unix seconds or milliseconds, defaulting to arrival
time. `sensor_id` names the node.

## Node position

```json
{"type": "sensor", "sensor_id": "tower-a", "lat": 39.7512, "lon": -105.0043, "accuracy_m": 3}
```

Send it at start-up and every few seconds if the node moves.

## Line of bearing (from a DF antenna)

```json
{"type": "bearing", "sensor_id": "tower-a", "sensor_lat": 39.7512, "sensor_lon": -105.0043,
 "emitter_id": "2.4G-ocusync-1", "bearing_deg": 212.5, "sigma_deg": 5,
 "freq_mhz": 2440, "label": "ocusync", "track_hint": "60:60:1F:12:34:56"}
```

* `bearing_deg`: degrees **true** (correct for magnetic declination).
* `sigma_deg`: 1-σ accuracy of the DF unit. It sets the weighting and the
  size of the error ellipse.
* `emitter_id`: any stable name for the transmitter. Every node must use the
  same name for the same signal.
* `label` (optional): protocol guess, used for identification (`ocusync`,
  `lightbridge`, `skylink`, `elrs`, `crossfire`, `analog-fpv-5.8`, ...).
* `track_hint` (optional): MAC or serial of the decoded drone this controller
  belongs to. When set, the RF fix becomes that drone's pilot position and is
  cross-checked against its broadcast.

## Signal strength (no DF antenna)

```json
{"type": "rssi", "sensor_id": "node-3", "sensor_lat": 39.75, "sensor_lon": -105.01,
 "emitter_id": "2.4G-ocusync-1", "rssi": -71.5}
```

You need 3 or more spots. The result is coarse.

## Raw frames (the program decodes them)

```json
{"type": "raw", "transport": "ble", "payload_hex": "0d01...", "mac": "E4:5F:01:AA:10:01", "rssi": -80}
```

| `transport` | `payload_hex` contains |
|---|---|
| `ble` | the 0xFFFA service-data value *after* the UUID: `0D`, counter, message or pack |
| `ble_adv` | the whole advertising payload (AD structures) |
| `wifi_beacon` | body of the vendor element (ID 221): `FA0BBC 0D` counter pack |
| `wifi_nan` | body of the NAN public action frame (starting `04 09 50 6F 9A 13`) |
| `dji_ie` | body of a DJI vendor element (`26 37 12 ...`) |
| `dji_ocusync` | decoded OcuSync DroneID payload (`pkt_len`, `unk`, `version`, ...) |

## Already-decoded drones

Any other object is read as a decoded drone. Nested objects and lists are
flattened, and common field names from other decoders are recognised:

| Field | Accepted names (examples) |
|---|---|
| serial / ID | `uas_id`, `serial_number`, `serial`, `basic_id`, `id` |
| drone position | `lat`/`latitude`, `lon`/`lng`/`longitude`, `alt_geo`/`altitude`/`geodetic_altitude`, `height`/`height_agl` |
| pilot position | `operator_lat`/`pilot_lat`/`app_lat`, `operator_lon`/`pilot_lon`/`app_lon` |
| home point | `home_lat`/`latitude_home`, `home_lon`/`longitude_home` |
| model | `product_type`/`device_type` (number = DJI code, text = model name) |
| other | `rssi`, `mac`, `ssid`, `speed`, `direction`, `operator_id`, `self_id`, `operator_location_type` |

Set `"type": "dji"` (or `"source": "dji-ocusync"`) for SDR DroneID output, so
the serial is treated as a DJI serial and the pilot position as the app GPS.
A position inside a sub-object named like *System* / *Operator* / *Pilot* /
*Home* is never mistaken for the drone's position.

If your receiver uses other names, add them to `ALIASES` in
`dronelocator/ingest.py`.

## Minimal node example (Python)

```python
import json, socket, time
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
KIT = ("10.42.0.1", 4210); TOKEN = "paste-token-here"
while True:
    bearing = read_my_df_unit()           # your hardware here
    s.sendto(json.dumps({"type": "bearing", "token": TOKEN, "sensor_id": "tower-a",
                         "sensor_lat": 39.7512, "sensor_lon": -105.0043,
                         "emitter_id": "2.4G-1", "bearing_deg": bearing, "sigma_deg": 6}).encode(), KIT)
    time.sleep(1)
```
