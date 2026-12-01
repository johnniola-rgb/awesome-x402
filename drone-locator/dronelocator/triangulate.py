"""Locate a transmitter that does not report its own position.

Used when the drone is not broadcasting Remote ID / DroneID (old, modified or
non-compliant aircraft, FPV builds) – or to cross-check a broadcast pilot
position, which can be spoofed. Two techniques, both passive:

**Bearing triangulation (preferred).** A direction-finding antenna reports a
line of bearing to the controller's uplink or the drone's video downlink.
Bearings are taken from several places: from several fixed nodes ("your own
towers"), or from one portable kit carried to several spots. Each bearing is
a line; the emitter sits where the lines cross. Solved as a weighted
least-squares problem in which each line is weighted by 1/(σ·range)² (a fixed
angular error grows into a larger cross-range error with distance).
Back-bearings and outliers are rejected iteratively.

**RSSI multilateration (fallback).** Three or more receivers at known spots
report signal strength. A log-distance path-loss model with an unknown
transmit power is fitted by grid search. Accuracy is coarse (tens to hundreds
of metres): multipath and body shadowing dominate. It is labelled as such.

**Moving pilots.** Every report carries a timestamp. Only reports inside a
sliding window are used and each is weighted by exp(-age/τ). The fix is
recomputed on every refresh, so when the pilot walks or drives off, the
estimate follows them, and the fix history becomes their track.

Why not "use the cell towers"? Locating a handset from the cellular network
needs the carrier's network data, which only the carrier (and law enforcement
with legal process) can get. A passive receiver cannot do it. Your own
receivers at surveyed spots do the same job: they are the "towers" here.
"""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

from .geo import LocalFrame, angle_diff
from .models import EmitterReport


@dataclass
class Fix:
    lat: float
    lon: float
    method: str                 # bearing | rssi
    n_used: int
    semi_major_m: float
    semi_minor_m: float
    orientation_deg: float      # of the major axis, degrees true
    cep50_m: float
    timestamp: float
    quality: str                # good | fair | poor
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {k: (round(v, 7) if isinstance(v, float) else v) for k, v in self.__dict__.items()}


@dataclass
class _Line:
    e: float
    n: float
    bearing: float
    sigma_rad: float
    weight: float               # recency weight
    sensor_id: str


def _solve_lines(lines: list[_Line], x0: Optional[tuple[float, float]] = None):
    """One weighted least-squares solve. Returns (x, y, cov) or None."""
    s_aa = s_ab = s_bb = r_a = r_b = 0.0
    for ln in lines:
        th = math.radians(ln.bearing)
        a, b = math.cos(th), -math.sin(th)          # unit normal to the line
        c = a * ln.e + b * ln.n
        if x0 is None:
            rng = 1000.0
        else:
            rng = max(30.0, math.hypot(x0[0] - ln.e, x0[1] - ln.n))
        var = (ln.sigma_rad * rng) ** 2               # cross-range variance (m²)
        w = ln.weight / var
        s_aa += w * a * a
        s_ab += w * a * b
        s_bb += w * b * b
        r_a += w * a * c
        r_b += w * b * c
    det = s_aa * s_bb - s_ab * s_ab
    if det <= 0 or not math.isfinite(det):
        return None
    x = (s_bb * r_a - s_ab * r_b) / det
    y = (s_aa * r_b - s_ab * r_a) / det
    cov = (s_bb / det, -s_ab / det, s_aa / det)       # (xx, xy, yy)
    return x, y, cov


def _ellipse(cov: tuple[float, float, float]) -> tuple[float, float, float]:
    xx, xy, yy = cov
    tr, dt = xx + yy, xx * yy - xy * xy
    disc = math.sqrt(max(0.0, tr * tr / 4 - dt))
    l1, l2 = tr / 2 + disc, max(0.0, tr / 2 - disc)
    # eigenvector angle measured from east (x) counter-clockwise -> convert to bearing
    ang = 0.5 * math.atan2(2 * xy, xx - yy)
    bearing = (90.0 - math.degrees(ang)) % 180.0
    return math.sqrt(l1), math.sqrt(l2), bearing


def triangulate_bearings(reports: list[EmitterReport], now: Optional[float] = None,
                         window_s: float = 120.0, tau_s: float = 40.0,
                         min_spread_deg: float = 8.0) -> tuple[Optional[Fix], str]:
    """Return (fix, reason). ``fix`` is None when geometry is insufficient."""
    now = now or time.time()
    recent = [r for r in reports if r.kind == "bearing" and r.bearing_deg is not None
              and 0 <= now - r.timestamp <= window_s]
    if len(recent) < 2:
        return None, "need bearings from at least 2 positions"

    frame = LocalFrame(sum(r.sensor_lat for r in recent) / len(recent),
                       sum(r.sensor_lon for r in recent) / len(recent))

    # Collapse repeated reports from the same spot (~10 m cell) into one line:
    # 50 reports from one node must not out-vote a single report from another.
    cells: dict[tuple, list[tuple[EmitterReport, float, float, float]]] = {}
    for r in recent:
        e, n = frame.to_en(r.sensor_lat, r.sensor_lon)
        w = math.exp(-(now - r.timestamp) / tau_s)
        cells.setdefault((r.sensor_id, round(e / 10), round(n / 10)), []).append((r, e, n, w))
    lines: list[_Line] = []
    for (sid, _, _), items in cells.items():
        wsum = sum(w for *_, w in items)
        sx = sum(w * math.sin(math.radians(r.bearing_deg)) for r, _, _, w in items)
        cx = sum(w * math.cos(math.radians(r.bearing_deg)) for r, _, _, w in items)
        mean_b = (math.degrees(math.atan2(sx, cx)) + 360) % 360
        e = sum(w * e for _, e, _, w in items) / wsum
        n = sum(w * n for _, _, n, w in items) / wsum
        sigma = min(r.sigma_deg for r, *_ in items)
        lines.append(_Line(e, n, mean_b, math.radians(max(1.0, sigma)), wsum / len(items), sid))

    if len(lines) < 2:
        return None, "all bearings were taken from one spot – move at least 50 m and take another"

    notes: list[str] = []
    sol = None
    for _ in range(6):
        spread = _max_spread(lines)
        if spread < min_spread_deg:
            return None, f"bearings nearly parallel ({spread:.0f}°) – move sideways to widen the angle"
        sol = _solve_lines(lines)
        if sol is None:
            return None, "geometry singular"
        for _ in range(3):  # reweight by range from the current estimate
            nxt = _solve_lines(lines, (sol[0], sol[1]))
            if nxt is None:
                break
            sol = nxt
        x, y, _ = sol
        # reject back-bearings and gross outliers, worst first
        worst, worst_score = None, 0.0
        for ln in lines:
            to = (math.degrees(math.atan2(x - ln.e, y - ln.n)) + 360) % 360
            resid = abs(angle_diff(to, ln.bearing))
            score = resid / math.degrees(ln.sigma_rad)
            if resid > 90:
                score = 1e9  # estimate is behind this antenna
            if score > 3.0 and score > worst_score:
                worst, worst_score = ln, score
        if worst is None:
            break
        if len(lines) <= 2:
            return None, "bearings do not intersect in front of both antennas"
        lines.remove(worst)
        notes.append(f"rejected outlier bearing from {worst.sensor_id}")

    assert sol is not None
    x, y, cov = sol
    a, b, orient = _ellipse(cov)
    lat, lon = frame.to_latlon(x, y)
    cep = 0.59 * (a + b)
    quality = "good" if cep < 50 and len(lines) >= 3 else "fair" if cep < 200 else "poor"
    return Fix(lat, lon, "bearing", len(lines), a, b, orient, cep,
               max(r.timestamp for r in recent), quality, notes), "ok"


def _max_spread(lines: list[_Line]) -> float:
    """Largest angle between any two lines (0-90°, lines are undirected)."""
    best = 0.0
    for i in range(len(lines)):
        for j in range(i + 1, len(lines)):
            d = abs(angle_diff(lines[i].bearing, lines[j].bearing)) % 180
            best = max(best, min(d, 180 - d))
    return best


def multilaterate_rssi(reports: list[EmitterReport], now: Optional[float] = None,
                       window_s: float = 60.0, path_loss_exp: float = 2.7,
                       p0_prior_dbm: float = -30.0, p0_sigma_db: float = 12.0) -> tuple[Optional[Fix], str]:
    """Fit position and 1-m reference power. With few receivers the free
    reference power lets far-away points fit the data as well as the true
    one, so a weak prior on it (typical handheld controller, ±12 dB) keeps
    the solution near the receivers unless the data insist otherwise."""
    now = now or time.time()
    recent = [r for r in reports if r.kind == "rssi" and r.rssi is not None
              and 0 <= now - r.timestamp <= window_s]
    if not recent:
        return None, "no signal-strength reports"
    frame = LocalFrame(sum(r.sensor_lat for r in recent) / len(recent),
                       sum(r.sensor_lon for r in recent) / len(recent))
    # average per spot
    spots: dict[tuple, list] = {}
    for r in recent:
        e, n = frame.to_en(r.sensor_lat, r.sensor_lon)
        spots.setdefault((r.sensor_id, round(e / 5), round(n / 5)), []).append((e, n, r.rssi))
    pts = [(sum(p[0] for p in v) / len(v), sum(p[1] for p in v) / len(v), sum(p[2] for p in v) / len(v))
           for v in spots.values()]
    if len(pts) < 3:
        return None, f"need signal strength from 3+ spots (have {len(pts)})"

    def cost(x: float, y: float) -> float:
        logs = [10 * path_loss_exp * math.log10(max(1.0, math.hypot(x - e, y - n))) for e, n, _ in pts]
        # best reference power for this spot (least squares with the prior folded in)
        k = (2.0 / p0_sigma_db) ** 2   # measurement noise ~2 dB
        p0 = (sum(r + l for (_, _, r), l in zip(pts, logs)) + k * p0_prior_dbm) / (len(pts) + k)
        return sum((p0 - l - r) ** 2 for (_, _, r), l in zip(pts, logs)) + k * (p0 - p0_prior_dbm) ** 2

    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    # Coarse grid, then refine the few best, well-separated cells: the cost
    # surface often has a second basin, and a single descent can land in it.
    step = 150.0
    grid = sorted(((cost(cx + i * step, cy + j * step), (cx + i * step, cy + j * step))
                   for i in range(-20, 21) for j in range(-20, 21)))
    seeds: list[tuple[float, float]] = []
    for _, p in grid:
        if all(math.hypot(p[0] - q[0], p[1] - q[1]) > 2 * step for q in seeds):
            seeds.append(p)
        if len(seeds) == 6:
            break
    results = []
    for best in seeds:
        span = 2 * step
        for _ in range(5):
            st = span / 10
            cand = [(best[0] + i * st, best[1] + j * st) for i in range(-10, 11) for j in range(-10, 11)]
            best = min(cand, key=lambda p: cost(*p))
            span /= 4
        results.append((cost(*best), best))
    c_min, best = min(results)
    rms = math.sqrt(c_min / len(pts))
    # Uncertainty: in each of 16 directions, find where the cost has risen by
    # the 2-D chi-square 68 % level for a field-realistic 4 dB per-reading
    # error; report the median of those distances. The error region is a long
    # banana along the poorly constrained axis, so this is deliberately crude.
    thresh = c_min + 2.3 * 16.0
    dists = []
    for k in range(16):
        a = k * math.pi / 8
        rr = 20.0
        while rr < 5000 and cost(best[0] + rr * math.cos(a), best[1] + rr * math.sin(a)) < thresh:
            rr *= 1.15
        dists.append(rr)
    radius = sorted(dists)[len(dists) // 2]
    lat, lon = frame.to_latlon(*best)
    return Fix(lat, lon, "rssi", len(pts), radius, radius, 0.0, radius,
               max(r.timestamp for r in recent), "poor" if radius > 150 else "fair",
               [f"signal-strength fit, residual {rms:.1f} dB – coarse estimate"]), "ok"


class Emitter:
    """All reports about one transmitter plus its fix history."""

    def __init__(self, emitter_id: str, max_reports: int = 2000):
        self.id = emitter_id
        self.reports: deque[EmitterReport] = deque(maxlen=max_reports)
        self.labels: set[str] = set()
        self.track_hint: Optional[str] = None
        self.fix: Optional[Fix] = None
        self.reason = "waiting for reports"
        self.history: deque[Fix] = deque(maxlen=500)
        self.last_seen = 0.0

    def add(self, r: EmitterReport) -> None:
        self.reports.append(r)
        self.last_seen = max(self.last_seen, r.timestamp)
        if r.label:
            self.labels.add(r.label)
        if r.track_hint:
            self.track_hint = r.track_hint

    def solve(self, now: Optional[float] = None, window_s: float = 120.0, tau_s: float = 40.0) -> Optional[Fix]:
        reports = list(self.reports)
        fix, reason = triangulate_bearings(reports, now, window_s, tau_s)
        if fix is None:
            rfix, rreason = multilaterate_rssi(reports, now, min(window_s, 60.0))
            if rfix is not None:
                fix, reason = rfix, "bearing fix unavailable (" + reason + "); using signal strength"
            elif any(r.kind == "rssi" for r in reports):
                reason = f"{reason}; {rreason}"
        self.reason = reason
        if fix is not None:
            if not self.history or self.history[-1].timestamp != fix.timestamp:
                self.history.append(fix)
            self.fix = fix
        return fix

    def to_dict(self) -> dict:
        now = time.time()
        recent = [r for r in self.reports if now - r.timestamp <= 120]
        return {
            "id": self.id, "labels": sorted(self.labels), "track_hint": self.track_hint,
            "last_seen": self.last_seen, "reason": self.reason,
            "fix": self.fix.to_dict() if self.fix else None,
            "history": [[f.lat, f.lon, f.timestamp] for f in list(self.history)[-200:]],
            "bearings": [{"lat": r.sensor_lat, "lon": r.sensor_lon, "bearing": r.bearing_deg,
                          "sigma": r.sigma_deg, "t": r.timestamp, "sensor": r.sensor_id}
                         for r in recent if r.kind == "bearing"][-60:],
        }
