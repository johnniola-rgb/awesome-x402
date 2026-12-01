import math
import random

import pytest

from dronelocator.geo import LocalFrame, haversine_m
from dronelocator.models import EmitterReport
from dronelocator.triangulate import Emitter, multilaterate_rssi, triangulate_bearings

F = LocalFrame(39.75, -105.0)
NODES = {"a": (-400, 300), "b": (450, 250), "c": (0, -450)}


def bearing(frm, to):
    return (math.degrees(math.atan2(to[0] - frm[0], to[1] - frm[1])) + 360) % 360


def reports(target, t, noise=0.0, rng=None, sigma=5.0, nodes=NODES):
    out = []
    for sid, p in nodes.items():
        lat, lon = F.to_latlon(*p)
        b = bearing(p, target) + (rng.gauss(0, noise) if rng else 0.0)
        out.append(EmitterReport("bearing", "e1", sid, lat, lon, t, bearing_deg=b % 360, sigma_deg=sigma))
    return out


def err_m(fix, target):
    return haversine_m(fix.lat, fix.lon, *F.to_latlon(*target))


def test_exact_bearings_intersect():
    fix, why = triangulate_bearings(reports((-350, -350), 1000.0), now=1000.0)
    assert why == "ok" and err_m(fix, (-350, -350)) < 1.0
    assert fix.n_used == 3 and fix.quality == "good"


def test_noisy_bearings_and_error_ellipse_is_honest():
    rng = random.Random(1)
    target = (120, 80)
    errs = []
    for k in range(50):
        rs = []
        for j in range(5):
            rs += reports(target, 1000.0 - j, noise=3.0, rng=rng)
        fix, _ = triangulate_bearings(rs, now=1000.0)
        errs.append((err_m(fix, target), fix.cep50_m))
    median_err = sorted(e for e, _ in errs)[len(errs) // 2]
    assert median_err < 40
    # the reported CEP should not be wildly optimistic
    assert sum(1 for e, c in errs if e <= 3 * c) >= 40


def test_two_positions_from_one_moving_kit():
    """Single portable kit: bearing, walk 300 m, bearing again."""
    target = (200, 600)
    rs = []
    for i, p in enumerate([(0, 0), (300, 0)]):
        lat, lon = F.to_latlon(*p)
        rs.append(EmitterReport("bearing", "x", "kit", lat, lon, 100.0 + i * 60, bearing_deg=bearing(p, target)))
    fix, _ = triangulate_bearings(rs, now=170.0)
    assert err_m(fix, target) < 1.0


def test_parallel_bearings_rejected():
    rs = []
    for i, p in enumerate([(0, 0), (10, 0)]):
        lat, lon = F.to_latlon(*p)
        rs.append(EmitterReport("bearing", "x", f"s{i}", lat, lon, 100.0, bearing_deg=0.0))
    fix, why = triangulate_bearings(rs, now=100.0)
    assert fix is None and "parallel" in why


def test_back_bearing_and_outlier_rejected():
    target = (-350, -350)
    rs = reports(target, 100.0)
    lat, lon = F.to_latlon(600, -600)
    rs.append(EmitterReport("bearing", "e1", "d", lat, lon, 100.0, bearing_deg=10.0))  # points away
    fix, _ = triangulate_bearings(rs, now=100.0)
    assert err_m(fix, target) < 2.0
    assert any("outlier" in n for n in fix.notes)


def test_old_reports_ignored_and_fix_follows_moving_pilot():
    em = Emitter("e1")
    start, end = (-350, -350), (-170, -290)
    for t in range(0, 120, 2):
        for r in reports(start, float(t)):
            em.add(r)
    f1 = em.solve(now=119.0, window_s=120, tau_s=40)
    assert err_m(f1, start) < 2
    for t in range(120, 240, 2):
        for r in reports(end, float(t)):
            em.add(r)
    f2 = em.solve(now=239.0, window_s=120, tau_s=40)
    assert err_m(f2, end) < 2
    assert len(em.history) == 2


def test_rssi_multilateration_coarse():
    target = (100, -50)
    rs = []
    rng = random.Random(3)
    for sid, p in {**NODES, "d": (300, -400)}.items():
        lat, lon = F.to_latlon(*p)
        d = math.hypot(target[0] - p[0], target[1] - p[1])
        rs.append(EmitterReport("rssi", "e", sid, lat, lon, 10.0, rssi=-30 - 27 * math.log10(d) + rng.gauss(0, 1)))
    fix, why = multilaterate_rssi(rs, now=10.0)
    assert why == "ok" and fix.method == "rssi"
    assert err_m(fix, target) < 120


def test_emitter_falls_back_to_rssi():
    em = Emitter("e")
    for sid, p in NODES.items():
        lat, lon = F.to_latlon(*p)
        em.add(EmitterReport("rssi", "e", sid, lat, lon, 50.0, rssi=-90.0))
    fix = em.solve(now=50.0)
    assert fix is not None and fix.method == "rssi" and "signal strength" in em.reason
