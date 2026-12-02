"""Stage 4: turn placed floors into application rooms, buildings and placements."""
from __future__ import annotations

from collections import Counter, defaultdict

import numpy as np
from shapely.geometry import Point, Polygon

from . import geo, shapes
from .common import BUILD, CONFIG, SNAPSHOT, floor_sort_key, read_json, stable_id
from .georef import crosswalk

OLD_TYPE = {"study": "Study", "default": "Default", "Library Study Room": "Study"}
GENERIC = {"", "Default"}


def _geo_ring(pts):
    return [{"latitude": round(lat, 9), "longitude": round(lon, 9)} for lat, lon in (geo.to_geo(x, y) for x, y in pts)]


def _valid_as_written(poly, stats):
    """The polygon as the app will read it (rounded lat/lon) must be valid too. A ring that
    crosses itself there is snapped to a 1 mm grid and repaired; the largest piece is kept."""
    import shapely
    def written(coords):
        return [geo.to_local(c["latitude"], c["longitude"]) for c in _geo_ring(coords)]
    if Polygon(written(poly.exterior.coords), [written(h.coords) for h in poly.interiors]).is_valid:
        return poly
    fixed = shapely.make_valid(shapely.set_precision(shapely.make_valid(poly), 0.001))
    parts = [g for g in getattr(fixed, "geoms", [fixed]) if g.geom_type == "Polygon"]
    stats["repaired_ring"] += 1
    return max(parts, key=lambda q: q.area) if parts else poly


def _old_rooms(code, level):
    """Historical rooms of a floor: list of (record, polygon in local frame)."""
    out = []
    for r in shapes.old_floorplans().get(code, {}).get(level, {}).values():
        try:
            p = Polygon(shapes.ring_local(r["coordinates"][0])).buffer(0)
        except Exception:
            continue
        if not p.is_empty:
            out.append((r, p))
    return out


def assemble():
    cw = crosswalk()
    min_tier = read_json(CONFIG / "export.json")["min_tier"]
    rooms = defaultdict(lambda: defaultdict(dict))   # code -> level -> id -> room
    prov = {}                                        # room id -> provenance
    geom = {}                                        # room id -> local polygon
    placements = defaultdict(dict)
    floor_meta = {}                                  # (code, level) -> info
    fms_of = defaultdict(set)
    stats = Counter()

    for fid in sorted(cw):
        gp = BUILD / "georef" / f"{fid}.json"
        if not gp.exists():
            continue
        g = read_json(gp)
        if g.get("status") != "placed":
            continue
        codes = g["codes"]
        fps = {c: shapes.footprint(c) for c in codes}
        floors = shapes.load_floors(fid)
        for lv, f in floors.items():
            fi = g["floors"].get(lv)
            if not fi or fi["tier"] > min_tier:
                continue
            t = geo.Rigid.from_dict(fi["transform"])
            for s in f["spaces"]:
                ring = t.apply_array(s["ring"])
                poly = Polygon(ring, [t.apply_array(h) for h in s["holes"]])
                if not poly.is_valid:
                    poly = poly.buffer(0)
                    if poly.geom_type != "Polygon":
                        poly = max(getattr(poly, "geoms", [poly]), key=lambda q: q.area)
                if poly.is_empty or poly.area < 0.05:
                    stats["dropped_sliver"] += 1
                    continue
                poly = _valid_as_written(poly, stats)
                rp = poly.representative_point()
                code = codes[0]
                if len(codes) > 1:  # FMS building spans several application buildings
                    code = min(codes, key=lambda c: fps[c].distance(rp))
                rid = stable_id(SNAPSHOT, fid, lv, s["handle"] or "", str(round(s["area"], 2)))
                while rid in prov:
                    rid = stable_id(rid, "dup")
                room = {
                    "aliases": [s["room_name"]] if s["room_name"] else [],
                    "coordinates": [_geo_ring(poly.exterior.coords)] + [_geo_ring(h.coords) for h in poly.interiors],
                    "floor": {"buildingCode": code, "level": lv},
                    "id": rid,
                    "labelPosition": _geo_ring([(rp.x, rp.y)])[0],
                    "name": s["name"],
                    "type": s["type"],
                }
                rooms[code][lv][rid] = room
                geom[rid] = poly
                prov[rid] = {"fms_id": fid, "level": lv, "handle": s["handle"], "inventory_key": s["inv_key"],
                             "identity": s["method"], "ficm": s["ficm"], "use": s["use"],
                             "area_m2": s["area"], "area_ratio": s["area_ratio"], "placement_tier": fi["tier"],
                             "cad_label_xy": s["label_xy"]}
                fms_of[code].add(fid)
            # placement in the application's convention (pos = (x, -y) CAD metres)
            for code in codes:
                if lv not in rooms[code]:
                    continue
                pts = np.vstack([np.asarray(s["ring"]) for s in f["spaces"]])
                cx, cy = (pts.min(0) + pts.max(0)) / 2
                lat, lon = geo.to_geo(*t.apply(cx, cy))
                key = (code, lv)
                if key in floor_meta:   # second FMS source merged into the same app floor
                    floor_meta[key]["sources"].append({"fms_id": fid, **fi})
                    continue
                placements[code][lv] = {"angle": round((t.theta - 90) % 360, 6),
                                        "center": {"latitude": round(lat, 9), "longitude": round(lon, 9)},
                                        "pdfCenter": {"x": round(float(cx), 4), "y": round(float(-cy), 4)},
                                        "scale": 1.0}
                floor_meta[key] = {"sources": [{"fms_id": fid, **fi}], "transform": fi["transform"]}

    # ---- historical knowledge transfer (aliases, specific types, names for unlabeled) ----
    for code, lvls in rooms.items():
        for lv, rs in lvls.items():
            old = _old_rooms(code, lv)
            if not old:
                continue
            by_name = defaultdict(list)
            for r in rs.values():
                if r["name"]:
                    by_name[r["name"]].append(r)
            oc = Counter(o["name"] for o, _ in old)
            used_names = set(by_name)
            for o, op in old:
                nm = o["name"]
                target = None
                if nm and oc[nm] == 1 and len(by_name.get(nm, [])) == 1:
                    cand = by_name[nm][0]
                    if geom[cand["id"]].distance(op.representative_point()) < 6:
                        target = cand
                        stats["historical_name_agree"] += 1
                if target is None and nm and nm not in used_names:
                    # unlabeled new space sitting where the historical room was
                    c = op.representative_point()
                    for r in rs.values():
                        gpoly = geom[r["id"]]
                        if not r["name"] and gpoly.contains(c) and 0.6 < gpoly.area / op.area < 1.7 \
                                and gpoly.intersection(op).area > 0.6 * min(gpoly.area, op.area):
                            r["name"] = nm
                            prov[r["id"]]["identity"] = "historical"
                            used_names.add(nm)
                            target = r
                            stats["historical_name_transfer"] += 1
                            break
                if target is None:
                    continue
                for a in o.get("aliases") or []:
                    if a and a not in target["aliases"]:
                        target["aliases"].append(a)
                        stats["historical_alias"] += 1
                ot = OLD_TYPE.get(o.get("type", ""), o.get("type", ""))
                if target["type"] in GENERIC and ot not in GENERIC:
                    target["type"] = ot
                    prov[target["id"]]["type_source"] = "historical"
                    stats["historical_type"] += 1

    # Aliases of historical rooms that were merged or renumbered: give them to the new room
    # that contains the historical room's label point (e.g. food-court vendors).
    for code, lvls in rooms.items():
        for lv, rs in lvls.items():
            old = _old_rooms(code, lv)
            if not old:
                continue
            have = {a for r in rs.values() for a in r["aliases"]}
            for o, op in old:
                todo = [a for a in (o.get("aliases") or []) if a and a not in have]
                if not todo:
                    continue
                lp = Point(geo.to_local(o["labelPosition"]["latitude"], o["labelPosition"]["longitude"]))
                host = [r for r in rs.values() if geom[r["id"]].contains(lp)]
                if not host:
                    continue
                r = min(host, key=lambda x: geom[x["id"]].area)
                for a in todo:
                    r["aliases"].append(a)
                    have.add(a)
                    stats["historical_alias_contained"] += 1
                ot = OLD_TYPE.get(o.get("type", ""), o.get("type", ""))
                if ot in ("Food", "Dining", "Store") and r["type"] in GENERIC | {"Operational"}:
                    r["type"] = ot
                    prov[r["id"]]["type_source"] = "historical (contained vendor)"
                prov[r["id"]].setdefault("aliases_from", []).append(o["name"])

    # Rooms named from history: attach the inventory record when the number exists there.
    from . import inventory
    from .join import room_type
    inv_all = inventory.rooms()
    for rid, p in prov.items():
        if p["identity"] == "historical":
            for code, lvls in rooms.items():
                r = lvls.get(p["level"], {}).get(rid)
                if r:
                    rec = inv_all.get((p["fms_id"], p["level"]), {}).get(r["name"])
                    if rec:
                        p.update(inventory_key=rec["source_auto_key"], ficm=rec["Space Use (FICM)"].strip(),
                                 use=rec["Description"].strip())
                        if r["type"] in GENERIC:
                            r["type"] = room_type(rec["Space Use (FICM)"])
    return rooms, prov, geom, placements, floor_meta, fms_of, stats


def buildings_json(rooms, fms_of):
    old = shapes.old_buildings()
    out = {}
    for code, b in old.items():
        floors = sorted(rooms.get(code, {}), key=floor_sort_key)
        default = b.get("defaultFloor")
        if floors and default not in floors:
            default = "1" if "1" in floors else max(floors, key=lambda lv: len(rooms[code][lv]))
        fms = sorted(fms_of.get(code, []))
        out[code] = {
            "code": code,
            "defaultFloor": default,
            "defaultOrdinal": b.get("defaultOrdinal"),
            "entrances": b.get("entrances") or [],
            "floors": floors,
            "fmsId": float(int(fms[0])) if fms else None,
            "hitbox": b.get("hitbox") or None,
            "labelPosition": b["labelPosition"],
            "name": b["name"],
            "osmId": b.get("osmId") or "",
            "shapes": b["shapes"],
        }
    for code, b in shapes.osm_buildings().items():
        floors = sorted(rooms.get(code, {}), key=floor_sort_key)
        if not floors:
            continue
        hist = shapes.old_buildings().get(code, {})
        fp = shapes.footprint(code)
        lp = fp.representative_point()
        lat, lon = geo.to_geo(lp.x, lp.y)
        ground = [lv for lv in floors if floor_sort_key(lv)[0] >= 1]
        default = "1" if "1" in floors else (ground[0] if ground else floors[0])
        out[code] = {
            "code": code, "defaultFloor": hist.get("defaultFloor") if hist.get("defaultFloor") in floors else default,
            "defaultOrdinal": hist.get("defaultOrdinal"), "entrances": hist.get("entrances") or [],
            "floors": floors, "fmsId": float(int(b["fms_id"])), "hitbox": None,
            "labelPosition": {"latitude": round(lat, 9), "longitude": round(lon, 9)},
            "name": hist.get("name") or b["name"], "osmId": b["osm"][0].split("/")[1],
            "shapes": [[{"latitude": c["latitude"], "longitude": c["longitude"]} for c in r] for r in b["shapes"]],
        }
    return dict(sorted(out.items()))
