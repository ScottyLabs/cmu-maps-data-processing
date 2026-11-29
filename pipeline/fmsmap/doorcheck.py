"""Choose between footprint poses using where walkways meet the building.

A pose is supported when the drawing's exterior doors (door symbols on the outline,
or corridors, lobbies and stairs reaching it on floors near grade) sit where OSM
walkways, steps and entrance nodes meet the footprint. Validated on the 21 buildings
whose pose is known from historical room control: with the decision rule below it
decided 5 and was right on all 5; the 3 buildings it would have got wrong stayed
undecided. Decided cases were also checked by eye on the review sheets, which is why a
pose whose nearest door is still several metres from every walkway is not accepted.
"""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
from shapely.geometry import LineString, Point

from . import geo, shapes
from .common import CONFIG, floor_sort_key, read_json

CIRC = {"Corridor", "Vestibule", "Stairs", "Ramp"}
MIN_GAP_M = 2.0       # best pose must beat the runner-up by this mean distance
MIN_ATTACH = 2        # independent walkway contact points required
MAX_BEST_M = 5.5      # the supported pose must actually put doors near the walkways
SINGLE_BEST_M = 2.0   # with one contact only a near-exact match counts
SINGLE_GAP_M = 4.0
CAP_M = 10.0


@lru_cache(maxsize=1)
def walkways():
    p = CONFIG / "osm_walkways.json"
    if not p.exists():
        return [], []
    j = read_json(p)
    lines = [LineString([geo.to_local(a, b) for a, b in w]) for w in j["ways"] if len(w) >= 2]
    ents = [geo.to_local(a, b) for a, b in j["entrances"]]
    return lines, ents


def attach_points(fp):
    lines, ents = walkways()
    ring = fp.boundary
    out = []
    for ln in lines:
        if ln.distance(fp) > 3.0:
            continue
        for end in (Point(ln.coords[0]), Point(ln.coords[-1])):
            if end.distance(ring) < 3.0:
                out.append((end.x, end.y))
        if ln.intersects(fp.buffer(-1.0)):
            cut = ln.intersection(ring.buffer(1.5))
            for g in getattr(cut, "geoms", [cut]):
                if not g.is_empty:
                    c = g.centroid
                    out.append((c.x, c.y))
    out += [p for p in ents if Point(p).distance(ring) < 2.0]
    ded = []
    for p in out:
        if all(math.dist(p, q) > 2.0 for q in ded):
            ded.append(p)
    return ded


def door_points(floors):
    """{level: [(x, y)]} exterior-door evidence in each floor's own CAD frame."""
    out = {}
    for lv, f in floors.items():
        if not -1.5 <= floor_sort_key(lv)[0] <= 1.5:
            continue
        outline = shapes.floor_shape(f, close=0.8)
        if outline.is_empty:
            continue
        rim = outline.boundary.buffer(0.9)
        pts = [(x, y) for ln in f["lines"].get("door", []) for x, y in ln if rim.contains(Point(x, y))]
        if len(pts) < 2:
            pts = []
            for s, p in zip(f["spaces"], shapes.space_polys(f)):
                if s["type"] in CIRC or (s.get("use") or "") in ("Lobby", "Public Corridor", "Stairway"):
                    seg = p.boundary.intersection(outline.boundary.buffer(0.8))
                    for g in getattr(seg, "geoms", [seg]):
                        if g.geom_type == "LineString" and g.length > 0.8:
                            c = g.interpolate(0.5, normalized=True)
                            pts.append((c.x, c.y))
        if pts:
            out[lv] = pts
    return out


def score(pose_of_level, doors, attach):
    """Mean distance (m) from walkway contacts to the nearest exterior door under a pose."""
    pts = [pose_of_level(lv).apply(*p) for lv, ps in doors.items() for p in ps]
    if not pts or not attach:
        return None
    d = np.asarray(pts)
    return float(np.mean([min(np.min(np.linalg.norm(d - np.asarray(a), axis=1)), CAP_M) for a in attach]))


def decide(scores, n_attach):
    """Index of the supported pose among the first two, or None."""
    s = sorted((v, i) for i, v in enumerate(scores[:2]) if v is not None)
    if len(s) < 2 or n_attach < 1:
        return None
    (best, i), (second, _) = s
    if n_attach >= MIN_ATTACH and best <= MAX_BEST_M and second - best >= MIN_GAP_M:
        return i
    if best <= SINGLE_BEST_M and second - best >= SINGLE_GAP_M:
        return i
    return None
