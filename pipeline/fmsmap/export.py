"""Stage 6: write datasets/new (application files, manifest, provenance, reports)."""
from __future__ import annotations

import math
from functools import lru_cache
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor

import numpy as np
from shapely.geometry import LineString, Point

from . import assemble as asm
from . import geo, graph, navmesh, shapes
from .common import stable_id, BUILD, OUT, SOURCE, floor_sort_key, read_json, write_json

_CTX = {}


def _door_points(sources, level):
    pts = []
    for src in sources:
        f = _joined(src["fms_id"], level)
        t = geo.Rigid.from_dict(src["transform"])
        for ln in f["lines"].get("door", []):
            a = t.apply_array(ln)
            pts.extend(Point(x, y) for x, y in a)
    return pts


@lru_cache(maxsize=8)
def _joined(fid, level):
    """A joined floor file; a floor job reads it for doors, walls, door lines and outline."""
    return read_json(BUILD / "joined" / fid / f"{level}.json")


def _lines(sources, level, kind):
    out = []
    for src in sources:
        f = _joined(src["fms_id"], level)
        t = geo.Rigid.from_dict(src["transform"])
        out.extend(LineString(t.apply_array(ln)) for ln in f["lines"].get(kind, []) if len(ln) >= 2)
    return out


def _outline(sources, level):
    """Gross floor outline (A-SPAC-EXTR) in the local frame, or None."""
    from shapely.ops import unary_union
    from . import voids
    parts = []
    for src in sources:
        f = _joined(src["fms_id"], level)
        if f.get("exterior"):
            parts.append(shapes.transform_geom(voids.gross_outline(f), geo.Rigid.from_dict(src["transform"])))
    return unary_union(parts) if parts else None


def _geo(x, y):
    """Compact [latitude, longitude] pair (7 decimals, about 1 cm)."""
    lat, lon = geo.to_geo(x, y)
    return [round(lat, 7), round(lon, 7)]


def _ring_geo(poly):
    """Outer ring of a (multi)polygon, simplified, as lat/lon points."""
    if poly is None or poly.is_empty:
        return None
    g = max(getattr(poly, "geoms", [poly]), key=lambda p: p.area) if poly.geom_type != "Polygon" else poly
    if g.geom_type != "Polygon":
        return None
    return [_geo(x, y) for x, y in g.simplify(0.1).exterior.coords]


def _segments_geo(code, lv, segs):
    """Floor segments (local metres) -> segments.json entries (lat/lon). Doorway stubs keep
    no footprint: they are drawn as thin lines."""
    out = {}
    for s in segs:
        door = s["kind"] == "door"      # doorway stubs: nodes only, drawn as thin lines
        out[s["id"]] = {"kind": s["kind"], "floors": [f"{code}-{lv}"], "nodes": s["nodes"], "name": s["name"],
                        "length": s["length"], "width": None if door else s["width"],
                        "axis": [] if door else [_geo(x, y) for x, y in s["axis"]],
                        "footprint": [] if door else [r for r in [_ring_geo(s["footprint"])] if r],
                        **({"space": s["space"], "past": s["past"]} if "space" in s else {})}
    return out


def _floor_job(key):
    code, lv = key
    rooms, geom, meta = _CTX["rooms"][code][lv], _CTX["geom"], _CTX["floor_meta"][key]
    doors = _door_points(meta["sources"], lv)
    return key, navmesh.floor_graph(code, lv, rooms, geom, doors or None,
                                    _lines(meta["sources"], lv, "wall"), _lines(meta["sources"], lv, "door"),
                                    _outline(meta["sources"], lv))


REACH_ROOM = 45.0       # second-stage entrance reach (m), along a line that crosses no other building


def _footprints(buildings):
    """Building outlines in the local frame, for the entrance connector check."""
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    out = {}
    for code, b in sorted(buildings.items()):
        polys = [Polygon([geo.to_local(p["latitude"], p["longitude"]) for p in r]).buffer(0)
                 for r in b.get("shapes", []) if len(r) >= 3]
        if polys:
            out[code] = unary_union(polys)
    return out


def _reach_outdoors(code, lvls, rooms, out, xy, opts, okeys, footprints):
    """Second-stage entrance for a building whose ground floors have no circulation near
    an outdoor path (houses, small office buildings): the nearest node of any room on a
    ground-level floor, preferring circulation, then rooms people pass through, joined to
    the nearest outdoor node within REACH_ROOM along a line that crosses no other building.
    Returns (distance, node, outdoor node, level) or None."""
    from shapely.geometry import LineString
    from .navmesh import NAV_WALK, PASS_THROUGH
    others = [f.buffer(-0.5) for c, f in footprints.items() if c != code]
    cands = []
    for rank, lv in enumerate(lvls):
        for rid, r in sorted(rooms[code].get(lv, {}).items()):
            pen = 0.0 if r["type"] in NAV_WALK or r["type"] in graph.VERTICAL else 5.0 if r["type"] in PASS_THROUGH else 10.0
            cands.append((rid, pen + 4.0 * rank, lv))
    byroom = {}
    for nid, v in out.items():
        rid = v.get("roomId")
        if rid and v["floor"]["buildingCode"] == code and v["neighbors"]:
            byroom.setdefault(rid, []).append(nid)
    scored = []
    for rid, pen, lv in cands:
        for nid in sorted(byroom.get(rid, [])):
            if out[nid]["floor"]["level"] != lv:
                continue
            d = np.linalg.norm(opts - np.array(xy[nid]), axis=1)
            for i in np.argsort(d, kind="stable")[:8]:          # a few nearest, in case the first is blocked
                if d[i] <= REACH_ROOM:
                    scored.append((float(d[i]) + pen, float(d[i]), nid, okeys[i], lv, int(i)))
    for _s, d, nid, e, lv, i in sorted(scored)[:400]:
        ln = LineString([xy[nid], tuple(opts[i])])
        if not any(ln.intersects(f) for f in others if not f.is_empty):
            return d, nid, e, lv
    return None


def build_graph(rooms, geom, floor_meta, buildings, prov=None):
    _CTX.update(rooms=rooms, geom=geom, floor_meta=floor_meta)
    keys = [(c, lv) for c in sorted(rooms) for lv in sorted(rooms[c], key=floor_sort_key)]
    # largest floors first, one per task, so no worker is left with a long tail; results are
    # put back in key order, so the output does not depend on scheduling
    cost = {k: sum(geom[r].area for r in rooms[k[0]][k[1]] if r in geom) for k in keys}
    order = sorted(keys, key=lambda k: (-cost[k], k))
    with ProcessPoolExecutor() as ex:   # fork: workers inherit _CTX
        done = dict(zip(order, ex.map(_floor_job, order, chunksize=1)))
    results = [done[k] for k in keys]
    out, floor_stats = {}, {}
    room_nodes, walk_nodes = {}, {}
    xy = {}
    kinds, open_links = {}, []
    seg_out = {}
    for (code, lv), (nodes, edges, stats, rn, wn, kd, segs) in results:
        kinds.update(kd)
        seg_out.update(_segments_geo(code, lv, segs))
        open_links += [[a, b, k] for a, nb in edges.items() for b, (_d, k) in nb.items() if k and a < b]
        t = geo.Rigid.from_dict(floor_meta[(code, lv)]["transform"]).inverse()
        floor_stats[f"{code}-{lv}"] = stats
        room_nodes.update(rn)
        walk_nodes.update(wn)
        for nid, (rid, x, y) in nodes.items():
            lat, lon = geo.to_geo(x, y)
            cx, cy = t.apply(x, y)
            xy[nid] = (x, y)
            out[nid] = {"coordinate": {"latitude": round(lat, 9), "longitude": round(lon, 9)},
                        "floor": {"buildingCode": code, "level": lv}, "id": nid,
                        "neighbors": {b: {"dist": round(d, 3), "toFloorInfo": None} for b, (d, _e) in sorted(edges.get(nid, {}).items())},
                        "pos": {"x": round(cx, 3), "y": round(-cy, 3)}, "roomId": rid}
    n_vert = Counter()
    inferred_vertical = []        # guessed links, listed for review
    for code in sorted(rooms):
        found = graph.vertical_edges(code, list(rooms[code]), rooms[code], geom, room_nodes, walk_nodes, xy)
        found += graph.repair_vertical(code, rooms[code], geom, room_nodes, walk_nodes, [(e[4], e[5]) for e in found], xy)
        for a, b, d, kind, la, lb, evid in found:
            out[a]["neighbors"][b] = {"dist": round(d, 3), "toFloorInfo": {"toFloor": f"{code}-{lb}", "type": kind}}
            out[b]["neighbors"][a] = {"dist": round(d, 3), "toFloorInfo": {"toFloor": f"{code}-{la}", "type": kind}}
            n_vert[evid] += 1
            if evid == "inferred":
                inferred_vertical.append({"building": code, "from": la, "to": lb, "rooms": [out[a]["roomId"], out[b]["roomId"]],
                                          "offset_m": round(math.dist(xy[a], xy[b]), 2)})
            if seg_out:      # stairs and elevators are shared segments between floors
                ra, rb = out[a]["roomId"], out[b]["roomId"]
                name = rooms[code][la].get(ra, {}).get("name") or rooms[code][lb].get(rb, {}).get("name")
                fp = [_ring_geo(geom[r]) for r in (ra, rb) if r in geom]
                seg_out[stable_id("segment", *sorted((a, b)))] = {
                    "kind": "vertical", "floors": [f"{code}-{la}", f"{code}-{lb}"], "nodes": [a, b],
                    "name": f"Take the {kind.lower()} {name or ''} to floor {lb}".replace("  ", " "),
                    "length": round(d, 1), "width": None,
                    "axis": [[out[n]["coordinate"]["latitude"], out[n]["coordinate"]["longitude"]] for n in (a, b)],
                    "footprint": [r for r in fp if r]}
    # FMS buildings split into several application buildings: rejoin circulation that
    # crosses the split line on the same level.
    by_fms = defaultdict(set)
    for (code, lv), meta in floor_meta.items():
        for src in meta["sources"]:
            by_fms[(src["fms_id"], lv)].add(code)
    n_cross = 0
    for (fid, lv), codes in by_fms.items():
        codes = sorted(codes)
        for i, ca in enumerate(codes):
            for cb in codes[i + 1:]:
                for ra, rec_a in rooms[ca].get(lv, {}).items():
                    if rec_a["type"] not in graph.WALK or ra not in walk_nodes:
                        continue
                    for rb, rec_b in rooms[cb].get(lv, {}).items():
                        if rec_b["type"] not in graph.WALK or rb not in walk_nodes:
                            continue
                        if geom[ra].distance(geom[rb]) > graph.WALL:
                            continue
                        pa = np.array([xy[n] for n in walk_nodes[ra]]); pb = np.array([xy[n] for n in walk_nodes[rb]])
                        dm = np.linalg.norm(pa[:, None, :] - pb[None, :, :], axis=2)
                        ia, ib = np.unravel_index(np.argmin(dm), dm.shape)
                        na, nb = walk_nodes[ra][ia], walk_nodes[rb][ib]
                        d = round(float(dm[ia, ib]), 3)
                        out[na]["neighbors"][nb] = {"dist": d, "toFloorInfo": {"toFloor": f"{cb}-{lv}", "type": ""}}
                        out[nb]["neighbors"][na] = {"dist": d, "toFloorInfo": {"toFloor": f"{ca}-{lv}", "type": ""}}
                        n_cross += 1
    n_vert["cross_building_same_level"] = n_cross
    # outdoor network (historical OSM-derived) and entrances
    old = read_json(SOURCE / "datasets" / "old" / "floorplans" / "all-graph.json")
    outside = {k: v for k, v in old.items() if v["floor"]["buildingCode"] == "outside"}
    for k, v in outside.items():
        out[k] = {"coordinate": v["coordinate"], "floor": {"buildingCode": "outside", "level": "1"}, "id": k,
                  "neighbors": {n: {"dist": e["dist"], "toFloorInfo": None} for n, e in v["neighbors"].items() if n in outside},
                  "pos": None, "roomId": None}
    entr = []
    for code, b in buildings.items():
        if code not in rooms:
            continue
        cand = []
        for lv, rs in rooms[code].items():
            for rid, r in rs.items():
                for nid in walk_nodes.get(rid, []) + ([room_nodes[rid]] if rid in room_nodes and r["type"] in graph.VERTICAL else []):
                    cand.append((nid, lv))
        if not cand:
            continue
        arr = np.array([xy[n] for n, _ in cand])
        for e in b["entrances"]:
            if e not in outside:
                continue
            p = np.array(geo.to_local(outside[e]["coordinate"]["latitude"], outside[e]["coordinate"]["longitude"]))
            d = np.linalg.norm(arr - p, axis=1) + np.array([0 if lv == b["defaultFloor"] else 4.0 for _, lv in cand])
            i = int(np.argmin(d))
            real = float(np.linalg.norm(arr[i] - p))
            if real > 15:
                entr.append({"building": code, "entrance": e, "status": "unconnected", "nearest_m": round(real, 1)})
                continue
            nid, lv = cand[i]
            out[nid]["neighbors"][e] = {"dist": round(real, 3), "toFloorInfo": {"toFloor": "outside-1", "type": "Entrance"}}
            out[e]["neighbors"][nid] = {"dist": round(real, 3), "toFloorInfo": {"toFloor": f"{code}-{lv}", "type": "Entrance"}}
            entr.append({"building": code, "entrance": e, "status": "connected", "floor": lv, "dist_m": round(real, 1)})
    # Exterior doors in the drawings that lie within 25 m of an outdoor path.
    from . import doorcheck
    from .shapes import load_floors
    floors_of = {}            # each building's floors are read once, not once per floor

    def floors(fid):
        if fid not in floors_of:
            floors_of[fid] = load_floors(fid)
        return floors_of[fid]
    opts0 = np.array([geo.to_local(v["coordinate"]["latitude"], v["coordinate"]["longitude"]) for v in outside.values()])
    okeys0 = list(outside)
    node_by_floor = defaultdict(list)
    for nid, (x, y) in xy.items():
        fl = out[nid]["floor"]
        node_by_floor[(fl["buildingCode"], fl["level"])].append(nid)
    for (code, lv), meta in sorted(floor_meta.items()):
        if code not in buildings or not node_by_floor.get((code, lv)):
            continue
        cand = node_by_floor[(code, lv)]
        carr = np.array([xy[n] for n in cand])
        used = set()
        for src in meta["sources"]:
            doors = doorcheck.door_points({lv: floors(src["fms_id"])[lv]}).get(lv, [])
            t = geo.Rigid.from_dict(src["transform"])
            for p in doors:
                q = np.array(t.apply(*p))
                d_in = np.linalg.norm(carr - q, axis=1)
                i = int(np.argmin(d_in))
                if d_in[i] > 6:
                    continue
                d_out = np.linalg.norm(opts0 - q, axis=1)
                j = int(np.argmin(d_out))
                if d_out[j] > 25 or okeys0[j] in used:
                    continue
                used.add(okeys0[j])
                nid, e = cand[i], okeys0[j]
                d = round(float(d_in[i] + d_out[j]), 3)
                if e in out[nid]["neighbors"]:
                    continue
                out[nid]["neighbors"][e] = {"dist": d, "toFloorInfo": {"toFloor": "outside-1", "type": "Entrance"}}
                out[e]["neighbors"][nid] = {"dist": d, "toFloorInfo": {"toFloor": f"{code}-{lv}", "type": "Entrance"}}
                entr.append({"building": code, "entrance": e, "status": "drawing door", "floor": lv, "dist_m": round(float(d_out[j]), 1)})
    # Buildings no listed entrance reaches: join the closest outdoor node to ground-floor
    # circulation (inferred, reported) so the building is not an island.
    opts = np.array([geo.to_local(v["coordinate"]["latitude"], v["coordinate"]["longitude"]) for v in outside.values()])
    okeys = list(outside)
    footprints = _footprints(buildings)
    done = {e["building"] for e in entr if e["status"] in ("connected", "drawing door")}
    for code, b in buildings.items():
        if code not in rooms or code in done:
            continue
        lvls = [b["defaultFloor"]] + [lv for lv in ("1", "A", "LL", "G") if lv in rooms[code] and lv != b["defaultFloor"]]
        best = None
        for lv in lvls:
            for rid, r in rooms[code].get(lv, {}).items():
                for nid in walk_nodes.get(rid, []):
                    d = np.linalg.norm(opts - np.array(xy[nid]), axis=1)
                    i = int(np.argmin(d))
                    if best is None or d[i] < best[0]:
                        best = (float(d[i]), nid, okeys[i], lv)
            if best and best[0] < 12:
                break
        status = "inferred"
        if not (best and best[0] < 25):
            best = _reach_outdoors(code, lvls, rooms, out, xy, opts, okeys, footprints)
            status = "inferred (room)"
        if best:
            d, nid, e, lv = best
            out[nid]["neighbors"][e] = {"dist": round(d, 3), "toFloorInfo": {"toFloor": "outside-1", "type": "Entrance"}}
            out[e]["neighbors"][nid] = {"dist": round(d, 3), "toFloorInfo": {"toFloor": f"{code}-{lv}", "type": "Entrance"}}
            entr.append({"building": code, "entrance": e, "status": status, "floor": lv, "dist_m": round(d, 1)})
        else:
            entr.append({"building": code, "entrance": None, "status": "none"})
    if prov is not None:      # residential units drawn without a shared corridor (units.py)
        from . import units
        unit_entr, unit_stats = units.connect(out, xy, rooms, geom, prov, buildings, footprints, opts, okeys,
                                              seg_out if seg_out else None, _ring_geo)
        entr += unit_entr
        n_vert["unit_stair"] = unit_stats["unit stair"]
    write_json(BUILD / "inferred-vertical.json", inferred_vertical)
    write_json(BUILD / "node-kinds.json", {n: kinds.get(n, "outdoor") for n in sorted(out)})
    write_json(BUILD / "open-links.json", sorted(open_links))   # shortcuts and doorway pairs
    if seg_out:
        write_json(OUT / "floorplans" / "segments.json", dict(sorted(seg_out.items())), compact=True)
    return dict(sorted(out.items())), floor_stats, n_vert, entr


def main():
    rooms, prov, geom, placements, floor_meta, fms_of, stats = asm.assemble()
    buildings = asm.buildings_json(rooms, fms_of)
    from . import cores
    core_report = cores.classify(rooms, prov, geom, floor_meta)
    print('cores', core_report)
    from . import corecheck
    shaft_report = corecheck.apply(rooms, geom, placements, floor_meta, prov)
    core_report["shaft_consistency"] = shaft_report
    print('shafts', {k: len(v) for k, v in shaft_report.items()}, shaft_report)
    g, floor_stats, n_vert, entr = build_graph(rooms, geom, floor_meta, buildings, prov)
    floorplans = {c: {lv: dict(sorted(rooms[c][lv].items())) for lv in sorted(rooms[c], key=floor_sort_key)} for c in sorted(rooms)}
    plc = {c: {lv: placements[c][lv] for lv in sorted(placements[c], key=floor_sort_key)} for c in sorted(placements)}
    pois = read_json(SOURCE / "datasets" / "new" / "floorplans" / "osm-pois.json")
    fp = OUT / "floorplans"
    write_json(fp / "buildings.json", buildings, compact=True)
    write_json(fp / "floorplans.json", floorplans, compact=True)
    write_json(fp / "placements.json", plc, compact=True)
    write_json(fp / "all-graph.json", g, compact=True)
    write_json(fp / "osm-pois.json", pois, compact=True)
    write_json(BUILD / "provenance.json", prov, compact=True)
    write_json(BUILD / "floor-transforms.json",
               {f"{c}|{lv}": [{"fms_id": s["fms_id"], "transform": s["transform"]} for s in m["sources"]]
                for (c, lv), m in sorted(floor_meta.items())})
    write_json(BUILD / "graph-stats.json", {"floors": floor_stats, "vertical_edges": dict(n_vert), "entrances": entr,
                                            "assemble": dict(stats), "vertical_core_classifier": core_report})
    write_json(OUT / "provenance" / "rooms.json", prov, compact=True)
    from . import reports
    reports.write_all(buildings, floorplans, plc, g, pois, prov, floor_meta, floor_stats, n_vert, entr, stats, core_report)
    n_rooms = sum(len(r) for b in floorplans.values() for r in b.values())
    print("buildings", len(buildings), "with floors", sum(1 for b in buildings.values() if b["floors"]),
          "floors", sum(len(b) for b in floorplans.values()), "rooms", n_rooms, "nodes", len(g),
          "edges", sum(len(n["neighbors"]) for n in g.values()), "vertical", dict(n_vert),
          "entrances", Counter(e["status"] for e in entr), dict(stats))


if __name__ == "__main__":
    main()
