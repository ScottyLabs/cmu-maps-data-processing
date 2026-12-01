"""Vertical-shaft consistency: elevators and stairs must stack across a building's floors.

For each floor, its elevator/stair centroids are compared with same-type centroids on
all other floors of the building. A floor is consistent when its shafts land on shafts
elsewhere. When a single translation would make clearly more of them land, that
translation is proposed.
"""
from __future__ import annotations

import math
from collections import Counter

import numpy as np

TOL = 1.2


def _support(pts, others, shift):
    n = 0
    for k, (x, y) in pts:
        if any(k2 == k and math.hypot(x + shift[0] - x2, y + shift[1] - y2) < TOL for k2, (x2, y2) in others):
            n += 1
    return n


def check(floor_cores):
    """floor_cores: {level: [(kind, (x, y))]} in one local frame.

    Returns {level: {"cores", "aligned", "best_shift", "best_aligned"}}.
    """
    out = {}
    for lv, pts in floor_cores.items():
        others = [c for l2, cs in floor_cores.items() if l2 != lv for c in cs]
        if not pts or not others:
            continue
        cur = _support(pts, others, (0.0, 0.0))
        cands = Counter()
        for k, (x, y) in pts:
            for k2, (x2, y2) in others:
                if k2 == k:
                    cands[(round((x2 - x) / 0.5) * 0.5, round((y2 - y) / 0.5) * 0.5)] += 1
        best, best_n = (0.0, 0.0), cur
        for t, _ in cands.most_common(60):
            n = _support(pts, others, t)
            if n > best_n or (n == best_n and math.hypot(*t) < math.hypot(*best)):
                best, best_n = t, n
        out[lv] = {"cores": len(pts), "aligned": cur, "best_shift": [round(best[0], 2), round(best[1], 2)],
                   "best_aligned": best_n}
    return out


def apply(rooms, geom, placements, floor_meta, prov):
    """Shift floors whose shafts clearly stack better elsewhere; downgrade unresolved ones.

    Mutates rooms (coordinates, labelPosition), geom, placements, floor_meta and prov.
    Returns a report.
    """
    from shapely import affinity
    from shapely.geometry import Polygon

    from . import geo

    def to_geo_ring(coords):
        return [{"latitude": round(la, 9), "longitude": round(lo, 9)} for la, lo in (geo.to_geo(x, y) for x, y in coords)]

    report = {"shifted": [], "downgraded": [], "reviewed": []}
    # floors whose position was confirmed by review (config/georef_overrides.json, "floors_reviewed")
    from .georef import overrides
    reviewed = {(code, lv): why for ov in overrides().values() for code in ov.get("codes", [])
                for lv, why in (ov.get("floors_reviewed") or {}).items()}

    def keep(code, lv):
        if (code, lv) in reviewed:
            report["reviewed"].append({"floor": f"{code}-{lv}", "evidence": reviewed[(code, lv)]})
            return True
        return False

    for code, lvls in rooms.items():
        fc = {}
        for lv, rs in lvls.items():
            fc[lv] = [(r["type"], (geom[rid].centroid.x, geom[rid].centroid.y)) for rid, r in rs.items()
                      if r["type"] in ("Elevator", "Stairs") and geom[rid].area < 80]
        res = check(fc)
        for lv, r in res.items():
            shift = r["best_shift"]
            n, cur, best = r["cores"], r["aligned"], r["best_aligned"]
            meta = floor_meta[(code, lv)]
            src_methods = " ".join(s.get("method", "") for s in meta["sources"])
            if best >= 3 and best >= cur + 2 and best >= 0.6 * n and math.hypot(*shift) > 1.0:
                dx, dy = shift
                for rid, room in lvls[lv].items():
                    g = affinity.translate(geom[rid], dx, dy)
                    geom[rid] = g
                    room["coordinates"] = [to_geo_ring(g.exterior.coords)] + [to_geo_ring(h.coords) for h in g.interiors]
                    lp = geo.to_local(room["labelPosition"]["latitude"], room["labelPosition"]["longitude"])
                    room["labelPosition"] = to_geo_ring([(lp[0] + dx, lp[1] + dy)])[0]
                    prov[rid]["shaft_shift_m"] = [dx, dy]
                pl = placements[code][lv]
                cx, cy = geo.to_local(pl["center"]["latitude"], pl["center"]["longitude"])
                pl["center"] = to_geo_ring([(cx + dx, cy + dy)])[0]
                for s in meta["sources"]:
                    t = geo.Rigid.from_dict(s["transform"])
                    s["transform"] = geo.Rigid(t.theta, t.tx + dx, t.ty + dy, t.s).to_dict()
                meta["transform"] = meta["sources"][0]["transform"]
                report["shifted"].append({"floor": f"{code}-{lv}", "shift_m": shift, "shafts": n,
                                          "aligned_before": cur, "aligned_after": best})
                continue
            strong = any((s.get("control_points") or 0) >= 20 and (s.get("rms_m") or 9) <= 2.0 for s in meta["sources"])
            unresolved = n >= 3 and cur == 0 and not strong
            long_slide = "cross-floor registration" in src_methods and any(
                math.hypot(*(s.get("shift_m") or [0, 0])) > 15 for s in meta["sources"]) and cur == 0
            if (unresolved or long_slide) and not keep(code, lv):
                for rid in lvls[lv]:
                    prov[rid]["placement_tier"] = "C"
                    prov[rid]["shaft_check"] = "shafts do not stack with other floors"
                report["downgraded"].append({"floor": f"{code}-{lv}", "shafts": n, "aligned": cur})
    # floors with a long registration slide and no shafts at all
    for (code, lv), meta in floor_meta.items():
        if code in rooms and lv in rooms[code] and not any(
                r["type"] in ("Elevator", "Stairs") for r in rooms[code][lv].values()):
            if any("cross-floor registration" in s.get("method", "") and math.hypot(*(s.get("shift_m") or [0, 0])) > 15
                   for s in meta["sources"]) and not keep(code, lv):
                for rid in rooms[code][lv]:
                    prov[rid]["placement_tier"] = "C"
                    prov[rid]["shaft_check"] = "long registration slide with no shaft to confirm it"
                report["downgraded"].append({"floor": f"{code}-{lv}", "shafts": 0, "aligned": 0,
                                             "reason": "long registration slide, no shafts"})
    return report
