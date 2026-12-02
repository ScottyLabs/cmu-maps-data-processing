"""Stage 7: validate the exported dataset (schema, cross-file integrity, routing)."""
from __future__ import annotations

import heapq
import math
import sys
from collections import Counter, defaultdict
from typing import Any

from pydantic import BaseModel, ConfigDict, RootModel
from shapely.geometry import Polygon

from . import geo
from .common import OUT, read_json, write_json

ROOM_TYPES = {"Default", "Corridor", "Auditorium", "Office", "Classroom", "Operational", "Conference", "Study",
              "Laboratory", "Computer Lab", "Studio", "Workshop", "Vestibule", "Storage", "Restroom", "Stairs",
              "Elevator", "Ramp", "Dining", "Food", "Store", "Library", "Sport", "Parking", "Inaccessible", ""}


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Geo(_M):
    latitude: float
    longitude: float


class Pos(_M):
    x: float
    y: float


class FloorRef(_M):
    buildingCode: str
    level: str


class Building(_M):
    """Mirror of apps/dataflow models.buildings plus `hitbox`, which the importer reads."""
    name: str
    osmId: str
    floors: list[str]
    defaultFloor: str
    labelPosition: Geo
    shapes: list[list[Geo]]
    fmsId: float | None = None
    code: str | None = None
    entrances: list[str] | None = None
    defaultOrdinal: int | None = None
    hitbox: list[Geo] | None = None


class Room(_M):
    name: str
    labelPosition: Geo
    type: str
    id: str
    floor: FloorRef
    coordinates: list[list[Geo]]
    aliases: list[str] | None = None


class Placement(_M):
    center: Geo
    scale: float
    angle: float
    pdfCenter: Pos


class Neighbor(_M):
    dist: float
    toFloorInfo: dict[str, Any] | None = None


class Node(_M):
    neighbors: dict[str, Neighbor]
    coordinate: Geo
    floor: FloorRef
    id: str
    pos: Pos | None = None
    roomId: str | None = None


class Poi(_M):
    poiId: str
    type: str
    latitude: float
    longitude: float
    buildingCode: str | None = None
    floorLevel: str | None = None


def dijkstra(g, src, dst):
    dist = {src: 0.0}
    pq = [(0.0, src)]
    while pq:
        d, u = heapq.heappop(pq)
        if u == dst:
            return d
        if d > dist.get(u, math.inf):
            continue
        for v, e in g[u]["neighbors"].items():
            nd = d + e["dist"]
            if nd < dist.get(v, math.inf):
                dist[v] = nd
                heapq.heappush(pq, (nd, v))
    return None


def main():
    fp = OUT / "floorplans"
    b = read_json(fp / "buildings.json"); f = read_json(fp / "floorplans.json")
    p = read_json(fp / "placements.json"); g = read_json(fp / "all-graph.json"); pois = read_json(fp / "osm-pois.json")
    errors, warn = [], Counter()
    RootModel[dict[str, Building]].model_validate(b)
    RootModel[dict[str, dict[str, dict[str, Room]]]].model_validate(f)
    RootModel[dict[str, dict[str, Placement]]].model_validate(p)
    RootModel[dict[str, Node]].model_validate(g)
    RootModel[dict[str, Poi]].model_validate(pois)

    room_ids = {}
    for code, lvls in f.items():
        if code not in b:
            errors.append(f"floorplans building {code} missing from buildings")
        for lv, rooms in lvls.items():
            if lv not in b.get(code, {}).get("floors", []):
                errors.append(f"{code}-{lv} not listed in building floors")
            if lv not in p.get(code, {}):
                errors.append(f"{code}-{lv} has no placement")
            for rid, r in rooms.items():
                if rid in room_ids:
                    errors.append(f"duplicate room id {rid}")
                room_ids[rid] = (code, lv)
                if r["id"] != rid or r["floor"] != {"buildingCode": code, "level": lv}:
                    errors.append(f"room {rid} key/floor mismatch")
                if r["type"] not in ROOM_TYPES:
                    errors.append(f"room {rid} unknown type {r['type']}")
                ring = [geo.to_local(c["latitude"], c["longitude"]) for c in r["coordinates"][0]]
                holes = [[geo.to_local(c["latitude"], c["longitude"]) for c in h] for h in r["coordinates"][1:]]
                poly = Polygon(ring, holes)          # holes too: the app receives them
                if not poly.is_valid:
                    warn["invalid_polygon"] += 1
                if not r["name"]:
                    warn["unnamed_room"] += 1
                if r["type"] == "":
                    warn["untyped_room"] += 1
    for code, bd in b.items():
        if bd["floors"] and bd["defaultFloor"] not in bd["floors"]:
            errors.append(f"{code} default floor {bd['defaultFloor']} missing")
        for lv in bd["floors"]:
            if lv not in f.get(code, {}):
                errors.append(f"{code}-{lv} listed but has no rooms")
    for code, lvls in p.items():
        for lv in lvls:
            if lv not in f.get(code, {}):
                errors.append(f"placement {code}-{lv} without floorplan")
    asym = 0
    for nid, n in g.items():
        if n["id"] != nid:
            errors.append(f"node {nid} id mismatch")
        fl = n["floor"]
        if fl["buildingCode"] != "outside":
            if n["roomId"] not in room_ids:
                errors.append(f"node {nid} references missing room")
            elif room_ids[n["roomId"]] != (fl["buildingCode"], fl["level"]):
                errors.append(f"node {nid} floor differs from its room")
        for m, e in n["neighbors"].items():
            if m not in g:
                errors.append(f"node {nid} neighbour {m} missing")
            elif nid not in g[m]["neighbors"]:
                asym += 1
            if not (e["dist"] >= 0 and math.isfinite(e["dist"])):
                errors.append(f"edge {nid}->{m} bad dist")
    if asym:
        errors.append(f"{asym} one-directional edges")
    for pid, poi in pois.items():
        if poi["buildingCode"] and poi["floorLevel"] not in f.get(poi["buildingCode"], {}):
            errors.append(f"poi {pid} references missing floor")

    # connectivity: components over the whole graph
    seen, comps = {}, []
    for s in g:
        if s in seen:
            continue
        stack, c = [s], 0
        seen[s] = len(comps)
        while stack:
            u = stack.pop(); c += 1
            for v in g[u]["neighbors"]:
                if v in g and v not in seen:
                    seen[v] = len(comps); stack.append(v)
        comps.append(c)
    main_comp = max(range(len(comps)), key=lambda i: comps[i])
    room_node = defaultdict(list)
    for nid, n in g.items():
        if n["roomId"]:
            room_node[n["roomId"]].append(nid)
    reach = Counter(); per_building = defaultdict(lambda: [0, 0])
    for rid, (code, lv) in room_ids.items():
        r = f[code][lv][rid]
        if r["type"] == "Inaccessible":
            continue
        ok = any(seen[n] == main_comp for n in room_node.get(rid, []))
        per_building[code][0] += ok; per_building[code][1] += 1
        reach["reachable" if ok else ("no_node" if rid not in room_node else "disconnected")] += 1

    def find(code, lv, name):
        for rid, r in f.get(code, {}).get(lv, {}).items():
            if r["name"] == name and rid in room_node:
                return room_node[rid][0]
    routes = []
    tests = [("same floor", ("GHC", "4", "4401"), ("GHC", "4", "4215")),
             ("cross floor", ("WEH", "5", "5403"), ("WEH", "7", "7500")),
             ("cross building via outdoors", ("GHC", "6", "6115"), ("CUC", "1", "141")),
             ("cross campus", ("HH", "1", "1107"), ("TEP", "2", "2612")),
             ("residence to academic", ("DON", "1", "107"), ("DH", "2", "2315"))]
    for label, a, c in tests:
        na, nc = find(*a), find(*c)
        d = dijkstra(g, na, nc) if na and nc else None
        routes.append({"test": label, "from": "-".join(a), "to": "-".join(c),
                       "result": "missing endpoint" if not (na and nc) else ("no route" if d is None else f"{d:.0f} m")})
    report = {"errors": errors[:200], "error_count": len(errors), "warnings": dict(warn),
              "graph": {"nodes": len(g), "directed_edges": sum(len(n["neighbors"]) for n in g.values()),
                        "components": len(comps), "largest_component": comps[main_comp]},
              "room_reachability": dict(reach),
              "room_reachability_by_building": {k: f"{v[0]}/{v[1]}" for k, v in sorted(per_building.items())},
              "routes": routes}
    write_json(OUT / "reports" / "validation.json", report)
    print("errors", len(errors), errors[:8]); print("warnings", dict(warn)); print(report["graph"], dict(reach))
    for r in routes:
        print(" route", r)
    print({k: v for k, v in report["room_reachability_by_building"].items()})
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
