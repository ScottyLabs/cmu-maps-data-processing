"""Residential units that the floor graph leaves as islands.

Row houses and garden apartments (Margaret Morrison Apartments, the Roselawn rows) are
drawn as separate units with no shared corridor: each unit is reached through its own
front door and, if it has two storeys, by its own internal stair, which the drawing
often does not label. The floor graph therefore leaves each unit as an island.

A unit is joined only when the evidence is unambiguous:

- the island holds at least one residential space (FICM 9xx) and nothing but those and stairs,
- the island touches no circulation space of the building (corridor, vestibule, ramp,
  elevator) outside itself; if it did, the missing link would be an interior door, which
  this module does not guess.

Then, in rounds until nothing changes:

- an island on the default floor or the floor below it that reaches the building's outer
  wall gets a front door: its node nearest an outdoor path, along a line of at most
  REACH metres that crosses no other building;
- an island on any floor that stacks over (or under) a reachable residential space of the
  floor next to it is joined to that space by an inferred stair (the space overlap must
  cover half of the smaller one).

All such links are reported (entrances: "unit door"; vertical: "unit stair").
"""
from __future__ import annotations

from collections import Counter

import numpy as np

from .common import floor_sort_key

REACH = 45.0          # longest front-door connector (m)
OUTER = 1.5           # an island reaches the outer wall when a space is this close to the footprint edge (m)
STAIR = 8.0           # cost of an inferred unit stair, as for other inferred stairs
CIRCULATION = {"Corridor", "Vestibule", "Ramp", "Elevator"}


def _residential(ficm):
    return bool(ficm) and ficm.strip()[:1] == "9"


def _reach(out):
    seen = {n for n, v in out.items() if v["floor"]["buildingCode"] == "outside"}
    stack = list(seen)
    while stack:
        u = stack.pop()
        for w in out[u]["neighbors"]:
            if w not in seen:
                seen.add(w)
                stack.append(w)
    return seen


def _islands(out, code, lv, seen, by_floor):
    """Connected pieces of a floor (edges within the floor) that are not reachable."""
    nodes = [n for n in by_floor.get((code, lv), []) if out[n]["neighbors"] and n not in seen]
    left, comps = set(nodes), []
    for s in nodes:
        if s not in left:
            continue
        comp, stack = [], [s]
        left.discard(s)
        while stack:
            u = stack.pop()
            comp.append(u)
            for w in out[u]["neighbors"]:
                if w in left and out[w]["floor"]["buildingCode"] == code and out[w]["floor"]["level"] == lv:
                    left.discard(w)
                    stack.append(w)
        comps.append(sorted(comp))
    return comps


def connect(out, xy, rooms, geom, prov, buildings, footprints, opts, okeys, seg_out=None, ring_geo=None):
    """Join residential islands (see module doc). Mutates out (and seg_out). Returns
    (entrance records, Counter of links)."""
    from shapely.geometry import LineString
    from shapely.ops import unary_union
    from .common import stable_id
    from collections import defaultdict
    stats, entr = Counter(), []
    seen = _reach(out)
    by_floor, by_room = defaultdict(list), defaultdict(list)
    for n in sorted(out):
        v = out[n]
        if v["floor"]["buildingCode"] != "outside":
            by_floor[(v["floor"]["buildingCode"], v["floor"]["level"])].append(n)
            if v["roomId"]:
                by_room[v["roomId"]].append(n)
    reached = {out[n]["floor"]["buildingCode"] for n in seen}
    for code in sorted(rooms):
        fpc = footprints.get(code)
        if fpc is None or code not in buildings:
            continue
        # buildings with no way in at all are left alone (off campus: no outdoor network)
        if code not in reached:
            continue
        edge = fpc.boundary
        others = [f.buffer(-0.5) for c, f in footprints.items() if c != code and not f.is_empty]
        order = sorted(rooms[code], key=floor_sort_key)
        dflt = buildings[code]["defaultFloor"]
        ground = {dflt} | ({order[order.index(dflt) - 1]} if dflt in order and order.index(dflt) > 0 else set())
        circ = {lv: unary_union([geom[r] for r, rec in rooms[code][lv].items() if rec["type"] in CIRCULATION and r in geom])
                for lv in order}
        changed = True
        while changed:
            changed = False
            for lv in order:
                for comp in _islands(out, code, lv, seen, by_floor):
                    rids = sorted({out[n]["roomId"] for n in comp if out[n]["roomId"] in rooms[code][lv]})
                    res = [r for r in rids if _residential(prov.get(r, {}).get("ficm"))]
                    if not res or not all(r in res or rooms[code][lv][r]["type"] == "Stairs" for r in rids):
                        continue          # a unit has at least one residential space, and nothing but those and stairs
                    shape = unary_union([geom[r] for r in rids if r in geom])
                    if not circ[lv].is_empty and shape.buffer(0.3).intersects(circ[lv].difference(shape)):
                        continue          # touches a corridor: a missing interior door, not a unit
                    link = None
                    # stacked over/under a reachable residential space on the next floor
                    i = order.index(lv)
                    for j in (i - 1, i + 1):
                        if not 0 <= j < len(order):
                            continue
                        other = order[j]
                        best = None
                        for r in rids:
                            for r2, rec2 in rooms[code][other].items():
                                if r2 not in geom or not _residential(prov.get(r2, {}).get("ficm")):
                                    continue
                                inter = geom[r].intersection(geom[r2]).area
                                if inter < 0.5 * min(geom[r].area, geom[r2].area):
                                    continue
                                na = [n for n in comp if out[n]["roomId"] == r]
                                nb = [n for n in by_room.get(r2, []) if n in seen and out[n]["floor"]["level"] == other]
                                if na and nb and (best is None or inter > best[0]):
                                    best = (inter, na[0], nb[0], other)
                        if best:
                            link = ("stair",) + best[1:]
                            break
                    if link is None and lv in ground and shape.distance(edge) <= OUTER:
                        scored = []
                        for n in comp:
                            d = np.linalg.norm(opts - np.array(xy[n]), axis=1)
                            for k in np.argsort(d, kind="stable")[:8]:
                                if d[k] <= REACH:
                                    scored.append((float(d[k]), n, int(k)))
                        for d, n, k in sorted(scored)[:200]:
                            if not any(LineString([xy[n], tuple(opts[k])]).intersects(f) for f in others):
                                link = ("door", n, okeys[k], d)
                                break
                    if link is None:
                        continue
                    if link[0] == "stair":
                        _, a, b, other = link
                        out[a]["neighbors"][b] = {"dist": STAIR, "toFloorInfo": {"toFloor": f"{code}-{other}", "type": "Stairs"}}
                        out[b]["neighbors"][a] = {"dist": STAIR, "toFloorInfo": {"toFloor": f"{code}-{lv}", "type": "Stairs"}}
                        stats["unit stair"] += 1
                        if seg_out is not None:
                            seg_out[stable_id("segment", *sorted((a, b)))] = {
                                "kind": "vertical", "floors": [f"{code}-{lv}", f"{code}-{other}"], "nodes": [a, b],
                                "name": f"Take the stairs to floor {other}", "length": STAIR, "width": None,
                                "axis": [[out[n]["coordinate"]["latitude"], out[n]["coordinate"]["longitude"]] for n in (a, b)],
                                "footprint": [ring_geo(geom[out[n]["roomId"]]) for n in (a, b)] if ring_geo else None}
                    else:
                        _, a, e, d = link
                        out[a]["neighbors"][e] = {"dist": round(d, 3), "toFloorInfo": {"toFloor": "outside-1", "type": "Entrance"}}
                        out[e]["neighbors"][a] = {"dist": round(d, 3), "toFloorInfo": {"toFloor": f"{code}-{lv}", "type": "Entrance"}}
                        stats["unit door"] += 1
                        entr.append({"building": code, "entrance": e, "status": "unit door", "floor": lv, "dist_m": round(d, 1)})
                    seen |= set(comp)
                    stack = list(comp)
                    while stack:             # everything newly reachable through this unit
                        u = stack.pop()
                        for w in out[u]["neighbors"]:
                            if w not in seen:
                                seen.add(w)
                                stack.append(w)
                    changed = True
    return entr, stats
