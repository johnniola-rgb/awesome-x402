# Research notes

These are the findings that shaped the design, with sources. Checked December 2026.

## 1. What drones broadcast, and where the pilot is in it

**Remote ID (ASTM F3411; FAA Part 89; EU EN 4709-002).** Standard Remote ID
drones and add-on broadcast modules transmit Basic ID (serial), Location
(drone position, height, speed, status) and System messages over Bluetooth 4
legacy advertising, Bluetooth 5 Long Range, Wi-Fi Beacon and/or Wi-Fi NAN. The
System message carries the **operator location** and its type: *take-off*,
*live/dynamic* GNSS, or *fixed* (opendroneid enum
`ODID_OPERATOR_LOCATION_TYPE_TAKEOFF / LIVE_GNSS / FIXED`). The FAA means of
compliance (ASTM F3586-22) requires Standard Remote ID to report the
ground-station location as *dynamic* or *fixed*, so in the US the broadcast
should be the pilot's own position, updated as they move.
→ `remoteid.py` decodes all message types and all three transports. Byte
layouts follow the reference library opendroneid-core-c.

**DJI DroneID.** DJI's older proprietary broadcast contains the serial, drone
position, **home point**, and (since protocol v2) the **pilot app's GPS
position**. Wi-Fi models carry it in a beacon vendor element. OcuSync models
send it on the video link and need an SDR. The protocol was reverse-engineered
by Ruhr-University Bochum and CISPA (NDSS 2023). The AntSDR E200 now has DJI
DroneID decoding running on its ARM core.
→ `djiwifi.py` parses the record. The OcuSync path is supported through the
SDR bridge input.

**Serial numbers → manufacturer.** ANSI/CTA-2063-A serials begin with a
4-character ICAO-assigned manufacturer code. Confirmed codes: DJI **1581**
(DJI Remote ID serials are `1581F` + …), AgEagle/senseFly 1587, Dronetag 1596,
Atom UAV 1710, Auterion 1726, Watts Innovations 1785, BlueMark 1787. SkySafe
found some manufacturers broadcasting non-compliant serials (wrong length,
wrong prefix), so the length character is not enforced and the code table is
an editable JSON file.

## 2. Products in this space (what to buy instead of, or alongside, this tool)

| Product | Type | Relevance |
|---|---|---|
| **Dronetag RIDER** | Portable Remote ID receiver (BT + Wi-Fi), up to ~5 km | Off-the-shelf Remote ID receiver. Its output can be bridged in. |
| **AntSDR E200 + DJI DroneID firmware** | SDR | The way to hear OcuSync DroneID (pilot app position, home point) |
| **WarDragon** (DragonOS) | Pre-built portable kit: AntSDR, ESP32, decoders, TAK output | Nearest DIY-commercial equivalent of this kit. Can feed this UI. |
| **DedronePortable** | Man-portable passive RF detection, 3–6 km claimed, RF-360 line-of-bearing | Commercial pilot-locating DF |
| **DroneShield RfRecon** (Aug 2026) | Portable wideband sensing + DF + AI classification | Commercial DF/classification |
| **Rohde & Schwarz ARDRONIS Locate Compact** | DF and triangulation of drone video downlinks | Commercial DF |
| **Aaronia AARTOS** portable | DF / detection on its own RF hardware | Commercial DF |
| **KrakenSDR** | 5-channel coherent SDR, 24–1766 MHz | Cheap DF for sub-GHz control links |
| DJI Aeroscope | Discontinued DJI DroneID receiver | Gap now filled by SDR decoders and Remote ID |

## 3. Needs the original request didn't cover, now in the design

1. **Bluetooth 5 Long Range needs extra hardware.** Most tablets and Pis can't
   receive Coded PHY, and that is where much Remote ID range comes from. → ESP32
   serial input. The hardware list specifies an ESP32-S3/C3 receiver.
2. **Channel coverage.** Wi-Fi Remote ID sits on ch 6 and 149, and one hopping
   adapter misses packets. → Two adapters pinned to 6/149, and a weighted hop
   pattern when you only have one.
3. **Kit position.** Every bearing and range needs your own position. → gpsd
   input, tablet GPS over the WebSocket, and a `--position` fallback.
4. **Spoofed broadcasts.** Remote ID is unauthenticated in practice. → RF
   cross-check alert.
5. **Moving pilots.** → A sliding window with exponential recency weighting,
   a pilot-trail line, and a "pilot moved" alert.
6. **Offline operation.** The field often has no internet. → Leaflet is bundled,
   offline tile directory, radar view that needs no map at all.
7. **Evidence and handover.** → A JSON-lines log of every message, plus KML/GeoJSON
   export per drone for law enforcement or reports.
8. **Network security.** The case hotspot is reachable by bystanders. → Access
   token (auto-generated when not on localhost), token on the UDP input, TLS
   option, HTML-escaping of everything received over the air (SSIDs and Self-ID
   text are attacker-controlled).
9. **Night use.** → Red night-vision theme.
10. **Airline travel.** → Power bank ≤ 100 Wh, carry-on case size.
11. **Honest uncertainty.** → Error ellipses and quality grades on every RF fix,
    "inferred" labels on guessed take-off points, and confidence plus evidence on
    every identification.
12. **Radio-silent drones.** These are out of scope for RF. The documented
    options are radar, EO/IR and acoustic sensors.

## 4. Physics and accuracy expectations

* Controllers are much harder to detect than aircraft. One analysis gives
  roughly a 14:1 detection-range ratio for aircraft vs controller at 2.44 GHz
  on the same link budget (Berkeley Nucleonics app note). Expect to hear the
  drone well before you can DF the pilot.
* Bearing accuracy of handheld directional antennas is typically 5–15° in open
  terrain, and much worse near buildings because of reflections. Cross-range
  error is about range × bearing error in radians, so a 10° bearing at 1 km is
  about ±175 m. Shorten the range and widen the crossing angle to improve it.
* Signal-strength multilateration with 3–4 receivers gives 100 m or more of
  error in practice. Use it only as a cue.

## Legal and regulatory

*Not legal advice. Laws differ by country and change. Get counsel for
operational deployments.*

* **Receiving Remote ID** is its intended purpose: the FAA rule makes the
  broadcast publicly receivable.
* **Never transmit against a drone.** Jamming, spoofing, or taking control is
  illegal in the US (47 U.S.C. § 333, Communications Act; aircraft-sabotage
  and other federal statutes) for everyone except specifically authorised
  agencies. This tool has no transmit code paths.
* **Detection can still raise federal surveillance-law questions.** The
  August 2020 interagency advisory from FAA, DOJ, FCC and DHS says some
  detection technologies may implicate the Wiretap Act and the Pen
  Register/Trap and Trace statute, depending on what they capture. This
  program stores only broadcast identification and signal metadata (bearing,
  strength). It never stores video or control-link content.
* **Mitigation authority is narrow.** DHS, DOJ, DoD and DOE have statutory
  counter-UAS authority, extended by the FAA Reauthorization Act of 2024. A
  July 2026 DHS/DOJ interim final rule sets out a framework for state, local,
  tribal and territorial law enforcement, and requires FCC authorisation for
  RF-based counter-UAS equipment. Everyone else: detect and report, don't act.
* **Pilots.** Locating a pilot is useful for safety and security officers. Hand
  the location to police or the venue authority. Don't confront.
* **Privacy.** The evidence log holds people's locations. Restrict access,
  encrypt the disk, and delete logs on a set schedule.

## Sources

* opendroneid-core-c (reference ASTM F3411 implementation): https://github.com/opendroneid/opendroneid-core-c
* ASTM F3586-22 (FAA means of compliance for F3411): https://cdn.standards.iteh.ai/samples/112932/7efe6944332748d4a3c63213c034ecd2/ASTM-F3586-22.pdf
* ASTM F3411-22a overview: https://store.astm.org/f3411-22.html
* 14 CFR 89.505 (serial numbers, CTA-2063-A): https://www.ecfr.gov/current/title-14/chapter-I/subchapter-F/part-89/subpart-F/section-89.505
* DJI Remote ID serial "1581F" format: https://developer.dji.com/api-reference-v5/android-api/Components/IUASRemoteIDManager/IUASRemoteIDManager.html · https://ag.dji.com/newsroom/ag-news-faa-remote-id-compliance
* Manufacturer codes from FAA records: https://jrupprechtlaw.com/remote-id-compliance-research/ · https://docs.auterion.com/hardware-integration/additional-resources/remote-id/vehicle-serial-number · ICAO registry: https://www.icao.int/remote-id-number-registration
* SkySafe on non-compliant serials: https://blog.skysafe.io/drone-manufacturers-fail-faa-remote-id-requirements
* DJI DroneID reverse engineering (NDSS 2023): https://www.ndss-symposium.org/wp-content/uploads/2023-217-paper.pdf · https://github.com/RUB-SysSec/DroneSecurity
* AntSDR E200 DroneID detection: https://www.crowdsupply.com/microphase-technology/antsdr-e200/updates/dji-droneid-detection
* DragonSync / WarDragon: https://github.com/alphafox02/DragonSync
* Dronetag RIDER: https://advexure.com/products/dronetag-rider-drone-remote-id-receiver
* DedronePortable: https://www.dedrone.com/solutions/dedrone-portable
* DroneShield RfRecon: https://www.militaryaerospace.com/uncrewed/news/55397634/droneshield-launches-rfrecon-portable-rf-intelligence-system
* R&S ARDRONIS Locate: https://scdn.rohde-schwarz.com/ur/pws/dl_downloads/pdm/cl_brochures_and_datasheets/flyer/3647_5010_32/Ardronis-locate-bro-3647-5010-32-v0203.pdf
* Aaronia at IMS2026: https://www.everythingrf.com/videos/details/6264-ims2026-spotlight-aaronia-ag-demonstrates-direction-finding-and-drone-detection-solutions
* Controller vs aircraft detection range: https://www.berkeleynucleonics.com/docs/bnc-an-103-detecting-uas-and-operators.html
* FAA counter-UAS resources (2020 advisory): https://www.faa.gov/uas/resources/C_uas
* 2026 SLTT counter-UAS interim final rule: https://www.federalregister.gov/documents/2026/07/06/2026-13609/counter-uas-authority-for-state-local-tribal-and-territorial-law-enforcement-and-correctional
