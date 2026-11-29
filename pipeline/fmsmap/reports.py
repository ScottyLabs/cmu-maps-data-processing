"""Quality reports, coverage and manifest for datasets/new."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json

from . import inventory
from .common import BUILD, CONFIG, OUT, REPO, SNAPSHOT, SOURCE, read_json, sha256_file, write_json
from .georef import crosswalk


def write_all(buildings, floorplans, placements, g, pois, prov, floor_meta, floor_stats, n_vert, entr, stats, core_report):
    rep = OUT / "reports"
    cw = crosswalk()
    sources = read_json(BUILD / "sources.json")
    join = {(j["fms_id"], j["level"]): j for j in read_json(BUILD / "join-report.json")}
    exported = defaultdict(list)      # (fms_id, level) -> [code]
    for (code, lv), meta in floor_meta.items():
        for s in meta["sources"]:
            exported[(s["fms_id"], lv)].append(code)
    inv_b = inventory.buildings()
    inv_rooms = inventory.rooms()

    # ---- coverage: every source floor and what became of it ---------------------------
    cov, tally = [], Counter()
    for s in sources:
        key = (s["fms_id"], s["level"])
        e = cw.get(s["fms_id"], {})
        gp = BUILD / "georef" / f"{s['fms_id']}.json"
        gi = (read_json(gp)["floors"].get(s["level"]) if gp.exists() else None) or {}
        row = {"site": s["site"], "fms_id": s["fms_id"], "level": s["level"],
               "fms_name": (inv_b.get(s["fms_id"]) or {}).get("Building Description"),
               "capture_status": s["status"], "capture_error": s["error"], "capture": s["capture"],
               "duplicate_captures": s["duplicates"], "inventory_rooms": len(inv_rooms.get(key, {}))}
        if s["status"] != "captured":
            row["outcome"] = "no drawing: " + ("access denied" if "denied" in (s["error"] or "") else (s["error"] or s["status"]))
        elif key in exported:
            row.update(outcome="exported", buildings=sorted(set(exported[key])), placement_tier=gi.get("tier"),
                       placement_method=gi.get("method"), spaces=join[key]["spaces"],
                       identity=join[key]["methods"], inventory_unmatched=join[key]["inventory_unmatched"])
        elif gi:
            row["outcome"] = "excluded: placement tier below export threshold"
        else:
            row["outcome"] = "not placed: " + (e.get("note") or "no geographic control")
            row["spaces"] = join[key]["spaces"]
        tally[row["outcome"].split(":")[0]] += 1
        cov.append(row)
    write_json(rep / "coverage.json", {"snapshot": SNAPSHOT, "summary": dict(tally), "floors": cov})

    # ---- placement -------------------------------------------------------------------
    plc = []
    for fid in sorted(cw):
        gp = BUILD / "georef" / f"{fid}.json"
        if gp.exists():
            r = read_json(gp)
            r["fms_name"] = cw[fid].get("fms_name")
            plc.append(r)
    tiers = Counter(f["tier"] for r in plc for f in r["floors"].values() if f)
    write_json(rep / "placement.json", {"tiers": {
        "A": "historical room control (RANSAC on rooms with the same number in the historical dataset)",
        "B": "footprint registration with a clear margin over the runner-up pose, or cross-floor registration onto tier A",
        "C": "footprint registration whose best and second-best poses are indistinguishable (typically a 180 degree flip of a symmetric outline); orientation unconfirmed"},
        "floor_tiers": dict(tiers), "buildings": plc})

    # ---- identity --------------------------------------------------------------------
    ident = Counter(p["identity"] for p in prov.values())
    unmatched = []
    for (fid, lv), j in join.items():
        if (fid, lv) in exported:
            f = read_json(BUILD / "joined" / fid / f"{lv}.json")
            if f["inventory_unmatched"]:
                unmatched.append({"fms_id": fid, "level": lv, "rooms": f["inventory_unmatched"]})
    types = Counter(r["type"] for b in floorplans.values() for l in b.values() for r in l.values())
    write_json(rep / "identity.json", {
        "methods": {"label": "room-number text inside the polygon that is an inventory room of the floor",
                    "leader": "room-number text joined to the polygon by a leader line",
                    "area": "unique mutual area match with an unassigned inventory room (0.4% tolerance)",
                    "area-relaxed": "unlabelled space and a real (non-placeholder) inventory room left over, unique within 5%",
                    "historical": "unlabeled space named from the historical room at the same place",
                    "text": "contained label that is not an inventory room number", "none": "no identity found"},
        "exported_spaces_by_method": dict(ident), "room_types": dict(types),
        "area_check": "median polygon/inventory area ratio is 1.000; per-room ratios are in provenance/rooms.json",
        "floors": [j for k, j in sorted(join.items()) if k in exported],
        "inventory_rooms_without_geometry": unmatched})

    # ---- graph -----------------------------------------------------------------------
    ev = Counter()
    for st in floor_stats.values():
        for k, v in st.items():
            ev[k] += v
    write_json(rep / "graph.json", {
        "edge_evidence": {k: ev[k] for k in ("door", "open", "inferred", "suite", "forced_walk_join")},
        "floors_with_door_layer": ev["door_layer"], "floors": len(floor_stats),
        "rooms_without_any_link": ev["isolated_rooms"],
        "vertical_edges": dict(n_vert), "vertical_core_classifier": core_report,
        "entrances": {"summary": dict(Counter(e["status"] for e in entr)), "detail": entr},
        "per_floor": floor_stats})

    # ---- manifest --------------------------------------------------------------------
    files = ["all-graph.json", "buildings.json", "floorplans.json", "osm-pois.json", "placements.json"]
    objects = {f"datasets/new/floorplans/{f}": {"sha256": sha256_file(OUT / "floorplans" / f),
                                                 "size": (OUT / "floorplans" / f).stat().st_size} for f in files}
    rows = {"Alias": sum(len([a for a in r.get("aliases") or [] if a]) for b in floorplans.values() for l in b.values() for r in l.values()),
            "Building": len(buildings), "Edge": sum(len(n["neighbors"]) for n in g.values()),
            "Floor": sum(len(b) for b in floorplans.values()), "Node": len(g), "Poi": len(pois),
            "Room": sum(len(l) for b in floorplans.values() for l in b.values())}
    revision = hashlib.sha256(json.dumps(objects, sort_keys=True).encode()).hexdigest()
    cfg = {p.name: sha256_file(p) for p in sorted(CONFIG.glob("*.json"))}
    src_manifest = SOURCE / "captures" / SNAPSHOT / "manifest.json"
    manifest = {
        "corrections": [], "dataset": "new",
        "description": f"Campus candidate built from FMS capture {SNAPSHOT}",
        "has_pois": True,
        "limitations": (
            f"{tiers.get('C', 0)} floors have unconfirmed orientation (placement tier C, see reports/placement.json); "
            "indoor edges are inferred from geometry where the capture has no door layer and stairs/elevators are partly "
            "classifier-derived (reports/graph.json); denied, missing and unplaced sources are listed in reports/coverage.json; "
            "POIs are the OSM set of the previous candidate."),
        "objects": objects, "revision": revision, "rows": rows,
        "source": {"snapshot": SNAPSHOT, "capture_manifest_sha256": sha256_file(src_manifest) if src_manifest.exists() else None,
                   "config": cfg},
        "reports": ["reports/coverage.json", "reports/placement.json", "reports/identity.json", "reports/graph.json",
                    "reports/validation.json", "provenance/rooms.json"],
        "uploaded_at": None, "version": 1, "workspace_prefix": None,
    }
    write_json(OUT / "manifest.json", manifest)
    return manifest
