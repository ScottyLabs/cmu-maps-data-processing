"""Reconcile the source capture and the historical dataset against datasets/new.

Every building, floor, drawn space and inventory room of the capture, and every
building and room of the historical dataset, is either present in the export or
listed with the reason it is not.
"""
from __future__ import annotations

from collections import Counter, defaultdict

from shapely.geometry import Point, Polygon

from . import geo, inventory, shapes
from .common import BUILD, OUT, read_json, write_json
from .georef import crosswalk


def main():
    fp = read_json(OUT / "floorplans" / "floorplans.json")
    bj = read_json(OUT / "floorplans" / "buildings.json")
    prov = read_json(OUT / "provenance" / "rooms.json")
    cov = read_json(OUT / "reports" / "coverage.json")["floors"]
    cw = crosswalk()
    exported_floor = {(f["fms_id"], f["level"]) for f in cov if f["outcome"] == "exported"}
    reason_floor = {(f["fms_id"], f["level"]): f["outcome"] for f in cov}
    rep = {}

    # ---- buildings -------------------------------------------------------------------
    inv_b = inventory.buildings()
    all_ids = sorted(set(inv_b) | {f["fms_id"] for f in cov})
    by_fms = defaultdict(set)
    for p in prov.values():
        by_fms[p["fms_id"]].add(p["level"])
    b_rows, b_count = [], Counter()
    for fid in all_ids:
        floors = [f for f in cov if f["fms_id"] == fid]
        captured = [f for f in floors if f["capture_status"] == "captured"]
        exp = [f for f in floors if f["outcome"] == "exported"]
        if exp and len(exp) == len(captured):
            st = "all captured floors exported"
        elif exp:
            st = "partly exported"
        elif captured:
            st = "captured, not placed"
        elif floors:
            st = "no drawing in FMS (denied or absent)"
        else:
            st = "no floor records"
        b_count[st] += 1
        b_rows.append({"fms_id": fid, "name": (inv_b.get(fid) or {}).get("Building Description"),
                       "codes": cw.get(fid, {}).get("codes"), "floors": len(floors), "captured": len(captured),
                       "exported": len(exp), "status": st,
                       "reason": None if st == "all captured floors exported" else
                       (cw.get(fid, {}).get("note") or sorted({f["outcome"] for f in floors if f["outcome"] != "exported"}))})
    rep["fms_buildings"] = {"summary": dict(b_count), "buildings": b_rows}

    # ---- floors in the Floor Details report ---------------------------------------
    f_count = Counter()
    missing_floor_records = []
    for (fid, lv) in inventory.floors():
        k = (fid, lv)
        if k in exported_floor:
            f_count["exported"] += 1
        elif k in reason_floor:
            f_count[reason_floor[k].split(":")[0]] += 1
        else:
            f_count["listed in report, never offered by FMS navigation"] += 1
            missing_floor_records.append(f"{fid}/{lv}")
    rep["floor_report"] = {"summary": dict(f_count), "report_floors_not_in_capture": missing_floor_records}

    # ---- drawn spaces ------------------------------------------------------------------
    joined_spaces = 0
    exported_handles = Counter((p["fms_id"], p["level"]) for p in prov.values())
    s_count = Counter()
    for f in cov:
        if f["capture_status"] != "captured":
            continue
        k = (f["fms_id"], f["level"])
        j = read_json(BUILD / "joined" / f["fms_id"] / f"{f['level']}.json")
        n = len(j["spaces"])
        joined_spaces += n
        if k in exported_floor:
            s_count["exported"] += exported_handles[k]
            s_count["dropped as sliver (< 0.05 m2)"] += n - exported_handles[k]
        else:
            s_count["on unplaced floors"] += n
    rep["drawn_spaces"] = {"total": joined_spaces, **dict(s_count)}

    # ---- inventory rooms ---------------------------------------------------------------
    inv_keys_exported = {p["inventory_key"] for p in prov.values() if p.get("inventory_key")}
    r_count = Counter()
    unmatched = defaultdict(list)
    for (fid, lv), recs in inventory.rooms().items():
        for num, r in recs.items():
            k = (fid, lv)
            if r["source_auto_key"] in inv_keys_exported:
                r_count["in dataset (matched to a drawn space)"] += 1
            elif k in exported_floor:
                r_count["floor exported, no drawn space carries this number"] += 1
                unmatched[f"{fid}/{lv}"].append(num)
            elif k in reason_floor:
                r_count[reason_floor[k].split(":")[0] + " (floor)"] += 1
            else:
                r_count["floor not in capture"] += 1
    rep["inventory_rooms"] = {"total": sum(r_count.values()), "summary": dict(r_count),
                              "unmatched_on_exported_floors": dict(sorted(unmatched.items()))}

    # ---- historical dataset ----------------------------------------------------------
    old_b = shapes.old_buildings()
    old_fp = shapes.old_floorplans()
    hb = []
    for code, b in old_b.items():
        nb = bj.get(code)
        hb.append({"code": code, "name": b["name"], "in_new": nb is not None,
                   "old_floors": sorted(old_fp.get(code, {})), "new_floors": nb["floors"] if nb else []})
    lost_floors = [(h["code"], lv) for h in hb for lv in h["old_floors"] if lv not in h["new_floors"]]
    # historical rooms: present when a new room on the same building/floor covers its label point
    hr = Counter()
    missing_rooms = []
    for code, lvls in old_fp.items():
        for lv, rooms in lvls.items():
            new = [(r, Polygon([geo.to_local(c["latitude"], c["longitude"]) for c in r["coordinates"][0]]).buffer(0))
                   for r in fp.get(code, {}).get(lv, {}).values()]
            names = {r["name"] for r, _ in new}
            for r in rooms.values():
                lp = Point(geo.to_local(r["labelPosition"]["latitude"], r["labelPosition"]["longitude"]))
                if r["name"] and r["name"] in names:
                    hr["same name on same floor"] += 1
                elif any(p.buffer(1.0).contains(lp) for _, p in new):
                    hr["covered by a new room (renumbered or unnamed)"] += 1
                else:
                    hr["not covered"] += 1
                    missing_rooms.append(f"{code}/{lv}/{r['name'] or r['id'][:8]}")
    rep["historical"] = {"buildings": len(hb), "buildings_in_new": sum(h["in_new"] for h in hb),
                         "buildings_with_floors_before": sum(1 for h in hb if h["old_floors"]),
                         "floors_lost": lost_floors, "rooms": dict(hr), "rooms_not_covered_sample": missing_rooms[:200],
                         "aliases_before": sum(len(r.get("aliases") or []) for l in old_fp.values() for rs in l.values() for r in rs.values())}
    write_json(OUT / "reports" / "completeness.json", rep)
    print("FMS buildings:", dict(b_count))
    print("Floor report:", dict(f_count))
    print("Drawn spaces:", rep["drawn_spaces"])
    print("Inventory rooms:", rep["inventory_rooms"]["total"], dict(r_count))
    print("Historical: buildings", rep["historical"]["buildings"], "in new", rep["historical"]["buildings_in_new"],
          "| floors lost", lost_floors, "| rooms", dict(hr), "| aliases before", rep["historical"]["aliases_before"])


if __name__ == "__main__":
    main()
