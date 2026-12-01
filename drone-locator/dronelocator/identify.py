"""Work out the make/model of a detected drone from every clue available.

Clues, strongest first:

1. DJI DroneID ``product_type`` byte (exact model, DJI only)
2. Model string supplied by an SDR decoder
3. ANSI/CTA-2063-A serial number manufacturer code from Remote ID Basic ID
4. RF signature label from a direction-finding / SDR front end
5. Wi-Fi SSID pattern
6. MAC address OUI
7. Remote ID aircraft type (multirotor, fixed wing...) and Self-ID text

A serial whose manufacturer is a *broadcast module* maker (Dronetag,
BlueMark...) tells you the drone is a home-built or older aircraft fitted
with an add-on module, not who made the airframe.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

DB_PATH = Path(__file__).with_name("data") / "drone_db.json"


@dataclass
class Identity:
    manufacturer: Optional[str] = None
    model: Optional[str] = None
    ua_type: Optional[str] = None
    confidence: float = 0.0
    broadcast_module: bool = False
    evidence: list[str] = field(default_factory=list)

    def label(self) -> str:
        if self.manufacturer and self.model:
            return f"{self.manufacturer} {self.model}"
        if self.manufacturer:
            return f"{self.manufacturer} (model unknown)"
        return self.ua_type or "Unknown drone"

    def to_dict(self) -> dict[str, Any]:
        return {"manufacturer": self.manufacturer, "model": self.model, "ua_type": self.ua_type,
                "confidence": round(self.confidence, 2), "broadcast_module": self.broadcast_module,
                "evidence": self.evidence, "label": self.label()}


class Identifier:
    def __init__(self, db_path: Path = DB_PATH):
        db = json.loads(Path(db_path).read_text())
        self.mfr_codes = {k: v for k, v in db["serial_manufacturer_codes"].items() if not k.startswith("_")}
        self.module_makers = set(db.get("broadcast_module_makers", []))
        self.dji_types = {int(k): v for k, v in db["dji_product_types"].items() if not k.startswith("_")}
        self.oui = {k.upper(): v for k, v in db["mac_oui"].items() if not k.startswith("_")}
        self.ssid = [(re.compile(p["regex"]), p) for p in db["ssid_patterns"]]
        self.rf = {k: v for k, v in db["rf_signatures"].items() if not k.startswith("_")}

    # -- individual clue parsers -------------------------------------------------

    def serial_manufacturer(self, serial: str) -> Optional[str]:
        """Return the manufacturer for a CTA-2063-A serial, else None."""
        s = serial.strip().upper()
        if len(s) < 6 or not re.fullmatch(r"[0-9A-HJ-NP-Z]{4}[1-9A-F][0-9A-HJ-NP-Z]+", s):
            return None
        # s[4] is the length of the remainder (hex). Some makers get it wrong
        # (SkySafe found mismatched lengths), so it is not enforced.
        return self.mfr_codes.get(s[:4])

    def identify(self, *, uas_id: str | None = None, id_type: str | None = None,
                 product_type: int | None = None, product_name: str | None = None,
                 macs: Iterable[str] = (), ssids: Iterable[str] = (), ua_type: str | None = None,
                 self_id: str | None = None, rf_labels: Iterable[str] = (),
                 dji_serial: str | None = None) -> Identity:
        ident = Identity(ua_type=ua_type)
        votes: dict[str, list[float]] = {}

        def vote(mfr: str, weight: float, why: str) -> None:
            votes.setdefault(mfr, []).append(weight)
            ident.evidence.append(why)

        if product_type is not None:
            model = self.dji_types.get(product_type)
            if model:
                ident.model = model
                vote("DJI", 0.95, f"DJI DroneID product type {product_type} = {model}")
            else:
                vote("DJI", 0.8, f"DJI DroneID broadcast (unlisted product type {product_type})")
        if dji_serial and product_type is None:
            vote("DJI", 0.8, "DJI DroneID broadcast")

        if product_name:
            ident.model = ident.model or product_name
            ident.evidence.append(f"Decoder reported model '{product_name}'")

        if uas_id and id_type in (None, "serial"):
            mfr = self.serial_manufacturer(uas_id)
            if mfr in self.module_makers:
                ident.broadcast_module = True
                ident.evidence.append(f"Serial {uas_id[:4]}… is an add-on broadcast module ({mfr})")
            elif mfr:
                vote(mfr, 0.9, f"Remote ID serial manufacturer code {uas_id[:4]} = {mfr}")
            elif id_type == "serial":
                ident.evidence.append(f"Serial manufacturer code {uas_id[:4]} not in database")

        for label in rf_labels:
            key = label.lower()
            for sig, desc in self.rf.items():
                if sig in key:
                    mfr = desc.split(" (")[0]
                    if mfr in ("DJI", "Autel"):
                        vote("Autel Robotics" if mfr == "Autel" else mfr, 0.6, f"RF signature: {desc}")
                    else:
                        ident.evidence.append(f"RF signature: {desc}")

        for ssid in ssids:
            for rx, p in self.ssid:
                if rx.search(ssid):
                    if p.get("manufacturer"):
                        vote(p["manufacturer"], 0.5, f"SSID '{ssid}' matches {p['manufacturer']}")
                    if p.get("model") and not ident.model:
                        ident.model = p["model"]
                    break

        for mac in macs:
            mfr = self.oui.get(mac.upper()[:8])
            if mfr:
                vote(mfr, 0.4, f"MAC OUI {mac.upper()[:8]} registered to {mfr}")

        if self_id:
            ident.evidence.append(f"Self-ID text: '{self_id}'")

        if votes:
            best = max(votes, key=lambda m: sum(votes[m]))
            ident.manufacturer = best
            total = sum(sum(w) for w in votes.values())
            # Independent clues for the winner combine as 1 - prod(1 - w);
            # conflicting clues for other makers scale it down.
            p_not = 1.0
            for w in votes[best]:
                p_not *= 1 - min(w, 0.99)
            ident.confidence = (1 - p_not) * (sum(votes[best]) / total)
            if ident.model and best != "DJI" and product_type is not None:
                ident.model = None  # model came from a DJI clue that lost the vote
        if ident.confidence == 0.0 and ident.ua_type:
            ident.confidence = 0.1
        return ident
