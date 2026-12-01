"""Stage 3: place every floor geographically.

Each floor gets a rigid transform (rotation + translation, scale 1 because the CAD
frame is metric) from CAD metres to the local east/north frame.

Evidence, strongest first:
  A  historical room control: rooms with the same number in the historical dataset
     give point pairs; RANSAC yields a transform with sub-2 m residuals.
  B  footprint registration: the floor outline is registered onto the building
     footprint; accepted as B only when the best pose clearly beats the runner-up.
  C  footprint registration with a weakly resolved symmetric alternative, or an
     identity assumption inherited from the crosswalk.
Floors without their own evidence inherit the building frame, after a cross-floor
check on stair/elevator cores and footprint containment that can detect and repair
drawings saved with a different CAD origin.
"""
from __future__ import annotations

import math
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache

import numpy as np
from shapely.geometry import Point, Polygon
from shapely.ops import unary_union

from . import doorcheck, fitshape, geo, rasterreg, shapes
from .common import BUILD, CONFIG, SOURCE, floor_sort_key, read_json, write_json

MIN_INLIERS = 6


@lru_cache(maxsize=1)
def crosswalk():
    return {e["fms_id"]: e for e in read_json(CONFIG / "buildings.json")["buildings"]}


@lru_cache(maxsize=1)
def address_points():
    """{fms_id: local xy} from config/address_points.json."""
    p = CONFIG / "address_points.json"
    if not p.exists():
        return {}
    return {f: geo.to_local(a["latitude"], a["longitude"]) for f, a in read_json(p)["buildings"].items()}


def address_pick(fid, codes, cands, stack):
    """Index of the only candidate whose outline holds this building's own address point
    and no address point of another FMS building sharing the footprint, else None."""
    pts = address_points()
    own = pts.get(fid)
    if own is None:
        return None
    others = [pts[f] for f, e in crosswalk().items() if f != fid and f in pts and set(e["codes"]) & set(codes)]
    if not others:
        return None   # a lone building holds its point in every pose: no information
    ok = []
    for i, c in enumerate(cands):
        g = shapes.transform_geom(stack, c["t"]).buffer(1.0)
        if g.contains(Point(own)) and not any(g.contains(Point(o)) for o in others):
            ok.append(i)
    return ok[0] if len(ok) == 1 else None


@lru_cache(maxsize=1)
def unit_points():
    """{fms_id: {unit: local xy}} for buildings whose county address points carry units."""
    p = CONFIG / "address_points.json"
    if not p.exists():
        return {}
    out = {}
    for f, a in read_json(p)["buildings"].items():
        us = {u["unit"]: geo.to_local(u["latitude"], u["longitude"]) for u in a.get("units") or []}
        if len({(round(x), round(y)) for x, y in us.values()}) >= 3:   # units must be spread out
            out[f] = us
    return out


def unit_pick(fid, floors, frame, cands):
    """Pose whose unit centroids (rooms named <unit><letter>) land on the units' address points."""
    import re
    us = unit_points().get(fid)
    if not us:
        return None, None
    acc = {}
    for lv, f in floors.items():
        if lv not in frame:
            continue
        for s, p in zip(f["spaces"], shapes.space_polys(f)):
            m = re.match(r"^(\d+)[A-Z]{1,2}$", s["name"] or "")
            if m and m.group(1) in us and not p.is_empty:
                c = p.centroid
                acc.setdefault(m.group(1), []).append((c.x + frame[lv][0], c.y + frame[lv][1], p.area))
    units = [u for u in acc if u in us]
    if len(units) < 3:
        return None, None
    cen = {u: (sum(x * a for x, y, a in acc[u]) / sum(a for *_, a in acc[u]),
               sum(y * a for x, y, a in acc[u]) / sum(a for *_, a in acc[u])) for u in units}
    errs = []
    for c in cands:
        d = [math.dist(c["t"].apply(*cen[u]), us[u]) for u in units]
        errs.append(round(sum(d) / len(d), 2))
    order = sorted(range(len(errs)), key=lambda i: errs[i])
    best = order[0]
    if errs[best] <= 4.0 and (len(order) == 1 or errs[order[1]] - errs[best] >= 3.0):
        return best, errs
    return None, errs


@lru_cache(maxsize=1)
def overrides():
    p = CONFIG / "georef_overrides.json"
    return read_json(p).get("buildings", {}) if p.exists() else {}


@lru_cache(maxsize=1)
def entrance_points():
    g = read_json(SOURCE / "datasets" / "old" / "floorplans" / "all-graph.json")
    out = {}
    for code, b in shapes.osm_buildings().items():
        out[code] = [geo.to_local(n["latitude"], n["longitude"]) for n in b["entrances"]]
    for code, b in shapes.old_buildings().items():
        pts = []
        for e in b.get("entrances") or []:
            n = g.get(e)
            if n:
                pts.append(geo.to_local(n["coordinate"]["latitude"], n["coordinate"]["longitude"]))
        out[code] = pts
    return out


def circ_mean(angles, weights):
    s = sum(w * math.sin(math.radians(a)) for a, w in zip(angles, weights))
    c = sum(w * math.cos(math.radians(a)) for a, w in zip(angles, weights))
    return math.degrees(math.atan2(s, c)) % 360


def historical_pairs(floor, codes):
    """Point pairs (CAD xy, local xy) from uniquely named rooms present in both datasets."""
    cnt = Counter(s["name"] for s in floor["spaces"])
    new = {s["name"]: s["label_xy"] for s in floor["spaces"] if s["name"] and cnt[s["name"]] == 1}
    src, dst, names = [], [], []
    for code in codes:
        o = shapes.old_floorplans().get(code, {}).get(floor["level"], {})
        oc = Counter(r["name"] for r in o.values())
        for r in o.values():
            nm = r["name"]
            if nm and oc[nm] == 1 and nm in new:
                try:
                    c = Polygon(shapes.ring_local(r["coordinates"][0])).buffer(0).representative_point()
                    xy = (c.x, c.y)
                except Exception:
                    continue
                src.append(new[nm]); dst.append(xy); names.append(nm)
    return np.array(src, float).reshape(-1, 2), np.array(dst, float).reshape(-1, 2), names


def translation_only(theta, src, dst):
    r = geo.Rigid(theta)
    d = dst - r.apply_array(src)
    return float(np.median(d[:, 0])), float(np.median(d[:, 1]))


def core_score(cores_f, t_f, solved_cores):
    """Number of floor cores whose centroid lands on a same-kind core of a neighbour."""
    n = 0
    for kind, c, _a, _p in cores_f:
        x, y = t_f.apply(*c)
        for k2, c2, _a2, _p2 in solved_cores:
            if k2 == kind and math.hypot(x - c2[0], y - c2[1]) < 1.5:
                n += 1
                break
    return n


def solve_building(fid, use_historical=True):
    cw = crosswalk()[fid]
    codes = cw["codes"]
    floors = shapes.load_floors(fid)
    ov = overrides().get(fid, {})
    if not floors:
        return {"fms_id": fid, "codes": codes, "status": "no captured floors", "floors": {}}
    if not codes or cw.get("control") not in ("historical", "osm"):
        return {"fms_id": fid, "codes": codes, "status": "no geographic control", "note": cw.get("note"),
                "floors": {lv: None for lv in floors}}
    fp = unary_union([shapes.footprint(c) for c in codes])
    fp_buf = fp.buffer(2.5)
    fshape = {lv: shapes.floor_shape(f) for lv, f in floors.items()}
    fcores = {lv: shapes.cores(f) for lv, f in floors.items()}
    levels = [lv for lv in floors if not fshape[lv].is_empty]
    result = {"fms_id": fid, "codes": codes, "floors": {}, "status": "placed"}
    T, info = {}, {lv: {} for lv in floors}

    # ---- A: historical room control -------------------------------------------------
    ev = {}
    if use_historical:
        for lv in levels:
            src, dst, _names = historical_pairs(floors[lv], codes)
            if len(src) >= MIN_INLIERS:
                t, mask = geo.ransac_rigid(src, dst, tol=3.0)
                if t is not None and mask.sum() >= MIN_INLIERS and mask.sum() >= 0.3 * len(src):
                    ev[lv] = (t, src[mask], dst[mask], len(src))
    theta_b = t_b = None
    tier = None
    if ev:
        theta_b = circ_mean([e[0].theta for e in ev.values()], [len(e[1]) for e in ev.values()])
        # Drop floors whose rotation disagrees with the building (mismatched room numbering).
        ev = {lv: e for lv, e in ev.items() if abs((e[0].theta - theta_b + 180) % 360 - 180) < 4}
    if ev:
        theta_b = circ_mean([e[0].theta for e in ev.values()], [len(e[1]) for e in ev.values()])
        tr = {lv: translation_only(theta_b, e[1], e[2]) for lv, e in ev.items()}
        w = {lv: len(e[1]) for lv, e in ev.items()}
        # Dominant cluster of translations = the building CAD frame.
        best = max(tr, key=lambda a: sum(w[b] for b in tr if math.dist(tr[a], tr[b]) < 2.5))
        cluster = [lv for lv in tr if math.dist(tr[lv], tr[best]) < 2.5]
        src = np.vstack([ev[lv][1] for lv in cluster]); dst = np.vstack([ev[lv][2] for lv in cluster])
        t_b = translation_only(theta_b, src, dst)
        tier = "A"
        for lv in ev:
            own = tr[lv]
            in_cluster = lv in cluster
            tx, ty = t_b if in_cluster else own
            T[lv] = geo.Rigid(theta_b, tx, ty)
            res = np.linalg.norm(T[lv].apply_array(ev[lv][1]) - ev[lv][2], axis=1)
            info[lv] = {"method": "historical-rooms" if in_cluster else "historical-rooms (own CAD origin)",
                        "tier": "A", "control_points": int(len(res)), "pairs": ev[lv][3],
                        "rms_m": round(float(np.sqrt((res**2).mean())), 2)}
    # ---- B/C: footprint registration -------------------------------------------------
    if theta_b is None:
        # 1. bring all floors into one CAD frame (repairs drawings with their own origin)
        order0 = sorted(levels, key=floor_sort_key)
        above = [lv for lv in order0 if floor_sort_key(lv)[0] >= 1] or order0
        ref_lv = max(above, key=lambda lv: fshape[lv].area)
        frame = {ref_lv: (0.0, 0.0)}
        reg_info = {}
        todo = [lv for lv in order0 if lv != ref_lv]
        while todo:
            lv = min(todo, key=lambda p: min(abs(order0.index(p) - order0.index(s)) for s in frame))
            near = sorted(frame, key=lambda s: abs(order0.index(lv) - order0.index(s)))[:2]
            refr = [np.asarray(sp["ring"]) + np.array(frame[s]) for s in near for sp in floors[s]["spaces"]]
            reg = rasterreg.register([np.asarray(sp["ring"]) for sp in floors[lv]["spaces"]], refr)
            moved = reg["score0"] < 0.85 * reg["score"] and math.hypot(*reg["shift"]) > 1.0
            frame[lv] = reg["shift"] if moved else (0.0, 0.0)
            reg_info[lv] = (moved, near, reg)
            todo.remove(lv)
        from shapely.affinity import translate as _tr
        stack = unary_union([_tr(fshape[lv], *frame[lv]) for lv in above]).buffer(0)
        every = unary_union([_tr(fshape[lv], *frame[lv]) for lv in order0]).buffer(0)
        # 2. pose candidates from the stacked outline and from single floors
        shared = cw.get("shared_footprint") or cw.get("partial_footprint")
        score = fitshape.iou if not shared else (lambda a, b: fitshape.containment(a, b) + 0.6 * _edge_share(a, b))
        raw = list(fitshape.fit_footprint(stack, fp, score=score))
        for lv in sorted(above, key=lambda lv: abs(math.log(max(fshape[lv].area, 1) / fp.area)))[:2]:
            raw += fitshape.fit_footprint(_tr(fshape[lv], *frame[lv]), fp, score=score)
        cands = []
        for s0, t in raw:
            st = shapes.transform_geom(stack, t)
            fit = score(st, fp)
            ch = fitshape.chamfer(st, fp) if not shared else 0.0
            cont = fitshape.containment(shapes.transform_geom(every, t), fp_buf)
            cands.append({"fit": round(fit, 4), "chamfer_m": round(ch, 2), "containment": round(cont, 3),
                          "score": round(fit - 0.05 * ch, 4), "t": t})
        cands.sort(key=lambda c: -c["score"])
        uniq = []
        for c in cands:
            if not any(abs((c["t"].theta - u["t"].theta + 180) % 360 - 180) < 10 and
                       math.hypot(c["t"].tx - u["t"].tx, c["t"].ty - u["t"].ty) < 4 for u in uniq):
                uniq.append(c)
        # walkway / exterior-door check between the two best poses
        doors = doorcheck.door_points(floors)
        attach = doorcheck.attach_points(fp)
        for c in uniq[:2]:
            c["door_walkway_m"] = doorcheck.score(
                lambda lv, t=c["t"]: t.compose(geo.Rigid(0, *frame[lv])) if lv in frame else t, doors, attach)
            if c["door_walkway_m"] is not None:
                c["door_walkway_m"] = round(c["door_walkway_m"], 2)
        door_pick = doorcheck.decide([c.get("door_walkway_m") for c in uniq], len(attach))
        addr_pick = address_pick(fid, codes, uniq, stack)
        upick, uerrs = unit_pick(fid, floors, frame, uniq)
        if upick is not None:
            addr_pick = upick
        if addr_pick is not None:
            door_pick = addr_pick
        pick = ov.get("candidate", door_pick if door_pick is not None else 0)
        if "pose_theta" in ov:   # reviewed pose, recorded by its rotation so candidate order cannot matter
            pick = min(range(len(uniq)), key=lambda i: abs((uniq[i]["t"].theta - ov["pose_theta"] + 180) % 360 - 180))
        if "theta" in ov:
            chosen = {"t": geo.Rigid(ov["theta"], ov["tx"], ov["ty"]), "score": None, "fit": None}
            margin = None
        else:
            chosen = uniq[pick]
            margin = round(uniq[0]["score"] - uniq[1]["score"], 4) if len(uniq) > 1 else 1.0
        theta_b, t_b = chosen["t"].theta, (chosen["t"].tx, chosen["t"].ty)
        clear = margin is not None and margin >= 0.07
        tier = "B" if (clear or ov.get("reviewed") or door_pick is not None) else "C"
        if cw.get("confidence_cap") == "C" and not ov.get("reviewed"):
            tier = "C"   # the cap reflects doubt about the footprint itself, which walkways cannot settle
        result["footprint_fit"] = {
            "candidates": [{**{k: v for k, v in c.items() if k != "t"}, **c["t"].to_dict()} for c in uniq[:4]],
            "chosen": pick, "margin": margin, "override": bool(ov), "reference_floor": ref_lv,
            "walkway_contacts": len(attach),
            "decided_by_walkways": door_pick is not None and addr_pick is None and "candidate" not in ov and "pose_theta" not in ov,
            "decided_by_address_point": addr_pick is not None and "candidate" not in ov and "pose_theta" not in ov,
            "unit_address_error_m": uerrs,
            "review": {k: ov[k] for k in ("evidence", "source") if k in ov} or None}
        base0 = geo.Rigid(theta_b, *t_b)
        for lv in order0:
            T[lv] = base0.compose(geo.Rigid(0, *frame[lv]))
            if lv == ref_lv:
                how = (" + aerial photo review" if ov.get("source") == "aerial" else
                       " + lidar review" if ov.get("source") == "lidar" else
                       " + address point" if addr_pick is not None else
                       " + walkway doors" if door_pick is not None else "")
                info[lv] = {"method": "footprint-fit" + how, "tier": tier}
            else:
                moved, near, reg = reg_info[lv]
                good = reg["area"] > 0.9 and reg["wall"] > 0.45
                info[lv] = ({"method": f"cross-floor registration (vs {','.join(near)})",
                             "tier": tier if good else "C",
                             "registration": {k: round(v, 3) for k, v in reg.items() if k != "shift"},
                             "shift_m": [round(v, 2) for v in reg["shift"]]} if moved else
                            {"method": "building-frame", "tier": tier,
                             "registration": {k: round(reg[k], 3) for k in ("area0", "wall0", "score")}})

    # ---- remaining floors: inherit the frame, verify against placed neighbours ---------
    def local_cores(lv):
        return [(k, T[lv].apply(*c), a, None) for k, c, a, _p in fcores[lv]]

    def local_rings(lv, t):
        return [t.apply_array(s["ring"]) for s in floors[lv]["spaces"]]

    fp_rings = [np.asarray(g.exterior.coords) for g in getattr(fp, "geoms", [fp])]
    order = sorted(levels, key=floor_sort_key)
    pending = [lv for lv in order if lv not in T]
    base = geo.Rigid(theta_b, *t_b)
    while pending:
        solved = [lv for lv in order if lv in T]
        lv = min(pending, key=lambda p: min(abs(order.index(p) - order.index(s)) for s in solved))
        near = sorted(solved, key=lambda s: abs(order.index(lv) - order.index(s)))[:2]
        ref = [r for s in near for r in local_rings(s, T[s])]
        reg = rasterreg.register(local_rings(lv, base), ref, fp_rings)
        moved = reg["score0"] < 0.85 * reg["score"] and math.hypot(*reg["shift"]) > 1.0
        if moved:
            T[lv] = geo.Rigid(theta_b, base.tx + reg["shift"][0], base.ty + reg["shift"][1])
            good = reg["area"] > 0.9 and reg["wall"] > 0.45
            info[lv] = {"method": f"cross-floor registration (vs {','.join(near)})",
                        "tier": ("B" if tier == "A" else tier) if good else "C",
                        "registration": {k: round(v, 3) for k, v in reg.items() if k != "shift"},
                        "shift_m": [round(v, 2) for v in reg["shift"]]}
        else:
            T[lv] = base
            info[lv] = {"method": "building-frame", "tier": tier,
                        "registration": {k: round(reg[k], 3) for k in ("area0", "wall0", "score")}}
        pending.remove(lv)

    for lv, shift in (ov.get("floor_shift") or {}).items():
        if lv in T:
            T[lv] = geo.Rigid(T[lv].theta, T[lv].tx + shift[0], T[lv].ty + shift[1])
            info[lv]["method"] += " + manual shift"

    # ---- QA --------------------------------------------------------------------------
    for i, lv in enumerate(order):
        nb = [order[j] for j in (i - 1, i + 1) if 0 <= j < len(order)]
        ref_cores = [c for s in nb for c in local_cores(s)]
        cont = fitshape.containment(shapes.transform_geom(fshape[lv], T[lv]), fp_buf)
        info[lv].update({
            "transform": T[lv].to_dict(),
            "footprint_containment": round(cont, 3),
            "cores": len(fcores[lv]),
            "cores_aligned": core_score(fcores[lv], T[lv], ref_cores),
            "area_m2": round(fshape[lv].area, 1),
        })
        result["floors"][lv] = info[lv]
    for lv in floors:
        if lv not in result["floors"]:
            result["floors"][lv] = None
    result["theta"] = round(theta_b, 3)
    result["tier"] = tier
    return result


def _edge_share(a, b):
    """Fraction of a's outline lying on b's outline (for part-of-footprint fits)."""
    if a.is_empty:
        return 0.0
    return a.boundary.intersection(b.boundary.buffer(0.9)).length / a.boundary.length


def _entrance_dist(floors, t, ents):
    """Mean distance from OSM entrance nodes to the nearest circulation space."""
    geoms = []
    for f in floors.values():
        for s, p in zip(f["spaces"], shapes.space_polys(f)):
            if s["type"] in ("Corridor", "Stairs", "Vestibule") and not p.is_empty:
                geoms.append(shapes.transform_geom(p, t))
    if not geoms:
        return None
    u = unary_union(geoms)
    return float(np.mean([u.distance(Point(p)) for p in ents]))


def _solve(args):
    return solve_building(*args)


def solve_duplexes(results):
    """Re-place pairs of FMS buildings sharing one footprint, each onto its own part."""
    from . import duplex
    by = {r["fms_id"]: r for r in results}
    pts = address_points()
    groups = {}
    for fid, e in crosswalk().items():
        if e.get("shared_footprint") and e["codes"] and fid in by and by[fid].get("status") == "placed":
            groups.setdefault(e["codes"][0], []).append(fid)
    for code, members in sorted(groups.items()):
        if len(members) != 2 or not all(m in pts for m in members):
            continue
        a, b = sorted(members)
        stacks, refs = {}, {}
        for fid in (a, b):
            r = by[fid]
            floors = shapes.load_floors(fid)
            ref = r["footprint_fit"]["reference_floor"]
            tref = geo.Rigid.from_dict(r["floors"][ref]["transform"])
            rel = {lv: tref.inverse().compose(geo.Rigid.from_dict(f["transform"])) for lv, f in r["floors"].items() if f}
            stacks[fid] = unary_union([shapes.transform_geom(shapes.floor_shape(floors[lv]), t) for lv, t in rel.items()])
            refs[fid] = rel
        fp = shapes.footprint(code)
        h = duplex.halves(fp, stacks[a].area, stacks[b].area, pts[a], pts[b])
        if h is None:
            for fid in (a, b):
                by[fid]["duplex"] = {"result": "no straight cut separates the two address points"}
                by[fid]["tier"] = "C"
                for fl in by[fid]["floors"].values():
                    if fl:
                        fl["tier"] = "C"
            continue
        placed = {}
        for fid, part in ((a, h[0]), (b, h[1])):
            c = fitshape.fit_footprint(stacks[fid], part, score=fitshape.iou)
            placed[fid] = (c[0][0], c[0][1], (c[0][0] - c[1][0]) if len(c) > 1 else None)
        A = shapes.transform_geom(stacks[a], placed[a][1])
        B = shapes.transform_geom(stacks[b], placed[b][1])
        overlap = A.intersection(B).area / min(A.area, B.area)
        for fid, part, G in ((a, h[0], A), (b, h[1], B)):
            fit, t, margin = placed[fid]
            own = G.buffer(1.0).contains(Point(pts[fid]))
            good = fit >= 0.85 and overlap <= 0.05 and own
            tier = "B" if good else "C"
            r = by[fid]
            for lv, rel in refs[fid].items():
                fl = r["floors"][lv]
                fl["transform"] = t.compose(rel).to_dict()
                fl["tier"] = tier
                fl["method"] = "duplex half (county address points)" + ("" if good else ", unconfirmed")
            r["tier"] = tier
            r["theta"] = round(t.theta, 3)
            r["duplex"] = {"part_area_m2": round(part.area, 1), "fit": round(fit, 4),
                           "margin": None if margin is None else round(margin, 4),
                           "overlap_with_partner": round(overlap, 3), "own_address_point_inside": own,
                           "partner": b if fid == a else a, "result": "confirmed" if good else "placed, unconfirmed"}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    use_hist = "--no-historical" not in argv
    only = [a for a in argv if not a.startswith("--")]
    fids = only or sorted(crosswalk())
    with ProcessPoolExecutor() as ex:
        results = list(ex.map(_solve, [(f, use_hist) for f in fids]))
    if not only:
        solve_duplexes(results)
    out = BUILD / ("georef" if use_hist else "georef-nohist")
    for r in results:
        write_json(out / f"{r['fms_id']}.json", r)
    for r in results:
        fl = [v for v in r["floors"].values() if v]
        if not fl:
            continue
        m = Counter(v["method"].split(" (")[0] for v in fl)
        low = [lv for lv, v in r["floors"].items() if v and v["footprint_containment"] < 0.8]
        ff = r.get("footprint_fit")
        extra = f" margin={ff['margin']} fit={ff['candidates'][0]['fit']}" if ff else ""
        print(r["fms_id"], ",".join(r["codes"]), "tier", r["tier"], "theta", r["theta"], dict(m), "low-containment", low, extra)


if __name__ == "__main__":
    main()
