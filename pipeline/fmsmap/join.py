"""Stage 2: give every space an identity, name and type.

Evidence, strongest first:
  label   room-number text (A-AREA-IDEN tag or RMNO layer) inside the polygon that is
          an inventory room number of this floor
  leader  an inventory room-number text outside any free polygon, tied by a leader line
  area    unique mutual area match against still-unassigned inventory rooms
  text    a contained label that is not an inventory room number (name only)
Inventory areas double as an independent check of the drawing scale.
"""
from __future__ import annotations

import math
import statistics
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

from shapely.geometry import Point, Polygon
from shapely.strtree import STRtree

from . import inventory
from .common import BUILD, CONFIG, SQFT, read_json, write_json

TYPES = read_json(CONFIG / "room_types.json")


def room_type(code: str) -> str:
    code = (code or "").strip()
    codes = TYPES["codes"]
    if code in codes:
        return codes[code]
    return codes.get(code.split(".")[0], TYPES["default"] if code not in ("", "(blank)", "020", "011") else "")


def _scale(obj, s):
    if isinstance(obj, list):
        if obj and isinstance(obj[0], (int, float)):
            return [round(v * s, 4) for v in obj]
        return [_scale(o, s) for o in obj]
    return obj


def join_floor(key):
    fms_id, level = key
    f = read_json(BUILD / "floors" / fms_id / f"{level}.json")
    inv = inventory.rooms().get((fms_id, level), {})
    spaces = f["spaces"]
    polys = [Polygon(s["ring"], s["holes"]) for s in spaces]
    tree = STRtree(polys) if polys else None

    def containing(x, y):
        if tree is None:
            return None
        p = Point(x, y)
        c = [i for i in tree.query(p) if polys[i].contains(p)]
        return min(c, key=lambda i: polys[i].area) if c else None

    texts, seen = [], set()
    for t in f["tags"] + f["text"]["rmno"]:
        k = (t["text"], round(t["x"], 1), round(t["y"], 1))
        if k not in seen:
            seen.add(k)
            texts.append(t)

    cands = defaultdict(list)
    loose = []
    for t in texts:
        i = containing(t["x"], t["y"])
        if i is None:
            i = containing(t["ax"], t["ay"])
        (cands[i].append(t["text"]) if i is not None else loose.append(t))

    def ratio(i, num):
        a = inv[num]["area_sf"]
        return polys[i].area / SQFT / a if a else None

    def err(i, num):
        r = ratio(i, num)
        return abs(math.log(r)) if r and r > 0 else 9.0

    # Scale check from unambiguous label matches.
    samples = []
    for i, ts in cands.items():
        v = {t for t in ts if t in inv}
        if len(v) == 1:
            r = ratio(i, next(iter(v)))
            if r:
                samples.append(r)
    scale_fix = 1.0
    med = statistics.median(samples) if samples else None
    if med and len(samples) >= 5 and abs(med - 1) > 0.03:
        scale_fix = 1 / math.sqrt(med)
        polys = [Polygon(_scale(s["ring"], scale_fix), _scale(s["holes"], scale_fix)) for s in spaces]

    def placeholder(num):
        return (inv[num].get("Description") or "").strip() in (
            "Inactive Area (CMU DOES NOT USE)", "Shaft", "Unfinished Area-Open To Below", "")

    assign, method = {}, {}
    used = defaultdict(list)
    for i, ts in sorted(cands.items()):
        # deterministic: best area match, then real rooms before placeholders, then number
        v = sorted({t for t in ts if t in inv}, key=lambda n: (err(i, n), placeholder(n), n))
        if v:
            assign[i], method[i] = v[0], "label"
            used[v[0]].append(i)

    # Leader lines: a room number placed outside its (small) room.
    leaders = f["lines"].get("leader", [])
    if leaders:
        pend = [t for t in loose if t["text"] in inv and t["text"] not in used]
        pend += [t for i, ts in cands.items() for t in texts
                 if t["text"] in ts and t["text"] in inv and t["text"] not in used and assign.get(i) != t["text"]]
        for t in pend:
            if t["text"] in used:
                continue
            reach = max(1.2, 2.5 * (t["size"] or 0.3)) * (scale_fix if scale_fix != 1 else 1)
            best = None
            for ln in leaders:
                for a, b in ((ln[0], ln[-1]), (ln[-1], ln[0])):
                    d = min(math.dist(a, (t["x"], t["y"])), math.dist(a, (t["ax"], t["ay"])))
                    if d <= reach:
                        j = containing(b[0] * 1.0, b[1] * 1.0)
                        if j is not None and j not in assign and (best is None or d < best[0]):
                            best = (d, j)
            if best and err(best[1], t["text"]) < 0.25:
                assign[best[1]], method[best[1]] = t["text"], "leader"
                used[t["text"]].append(best[1])

    # Unique mutual area match for the remainder.
    free_p = [i for i in range(len(polys)) if i not in assign]
    free_r = [n for n in inv if n not in used and inv[n]["area_sf"]]
    if free_p and free_r:
        best_r = {}
        for i in free_p:
            e = sorted((err(i, n), n) for n in free_r)
            if e and e[0][0] < 0.004 and (len(e) == 1 or e[1][0] > max(0.012, 3 * e[0][0])):
                best_r[i] = e[0][1]
        back = defaultdict(list)
        for i, n in best_r.items():
            back[n].append(i)
        for n, idx in back.items():
            if len(idx) == 1:
                rivals = sorted(err(i, n) for i in free_p)
                if len(rivals) == 1 or rivals[1] > max(0.012, 3 * rivals[0]):
                    assign[idx[0]], method[idx[0]] = n, "area"
                    used[n].append(idx[0])

    # Relaxed area match for real rooms (not placeholders) left over, onto spaces that
    # carry no label at all: within 5% and clearly better than the next candidate both ways.
    skip = {"Inactive Area (CMU DOES NOT USE)", "Shaft", "Unfinished Area-Open To Below", ""}
    unlabelled = [i for i in range(len(polys)) if i not in assign and not cands.get(i)]
    left = [n for n in inv if n not in used and inv[n]["area_sf"] and inv[n]["area_sf"] > 10
            and (inv[n]["Description"] or "").strip() not in skip]
    for n in left:
        e = sorted((err(i, n), i) for i in unlabelled if i not in assign)
        if not e or e[0][0] >= 0.05 or (len(e) > 1 and e[1][0] <= 3 * e[0][0] + 0.02):
            continue
        i = e[0][1]
        rivals = sorted(err(i, m) for m in left if m not in used)
        if len(rivals) > 1 and rivals[1] <= 3 * rivals[0] + 0.02:
            continue
        assign[i], method[i] = n, "area-relaxed"
        used[n].append(i)

    out_spaces = []
    for i, s in enumerate(spaces):
        num = assign.get(i)
        rec = inv.get(num) if num else None
        other = [t for t in dict.fromkeys(cands.get(i, [])) if t != num]
        name = num or (other[0] if other else "")
        r = ratio(i, num) if num else None
        p = polys[i]
        rp = p.representative_point()
        out_spaces.append({
            "handle": s["handle"],
            "ring": _scale(s["ring"], scale_fix) if scale_fix != 1 else s["ring"],
            "holes": _scale(s["holes"], scale_fix) if scale_fix != 1 else s["holes"],
            "area": round(p.area, 3),
            "label_xy": [round(rp.x, 3), round(rp.y, 3)],
            "name": name,
            "method": method.get(i, "text" if name else "none"),
            "area_ratio": round(r, 4) if r else None,
            "ficm": rec["Space Use (FICM)"].strip() if rec else None,
            "use": rec["Description"].strip() if rec else None,
            "type": room_type(rec["Space Use (FICM)"]) if rec else "",
            "room_name": (rec["Room Name"].strip() if rec and rec["Room Name"].strip() != num else "") or "",
            "inv_key": rec["source_auto_key"] if rec else None,
            "other_labels": other,
        })

    pieces = {n: len(v) for n, v in used.items() if len(v) > 1}
    f.update({
        "spaces": out_spaces, "scale_fix": round(scale_fix, 6),
        "area_ratio_median": round(med, 4) if med else None,
        "inventory_rooms": len(inv),
        "inventory_unmatched": sorted(n for n in inv if n not in used),
        "multi_piece": pieces,
    })
    if scale_fix != 1:
        for k in ("exterior", "interior", "bounds_m"):
            f[k] = _scale(f[k], scale_fix)
        for k in f["lines"]:
            f["lines"][k] = _scale(f["lines"][k], scale_fix)
        for grp in [f["tags"], *f["text"].values()]:
            for t in grp:
                for c in ("x", "y", "ax", "ay"):
                    t[c] = round(t[c] * scale_fix, 4)
    write_json(BUILD / "joined" / fms_id / f"{level}.json", f, compact=True)
    m = defaultdict(int)
    for s in out_spaces:
        m[s["method"]] += 1
    bad_area = sum(1 for s in out_spaces if s["area_ratio"] and abs(s["area_ratio"] - 1) > 0.05)
    return {"fms_id": fms_id, "level": level, "spaces": len(out_spaces), "inventory": len(inv),
            "methods": dict(m), "inventory_unmatched": len(f["inventory_unmatched"]),
            "scale_fix": f["scale_fix"], "area_ratio_median": f["area_ratio_median"],
            "area_mismatch": bad_area, "multi_piece": len(pieces)}


def main():
    src = [r for r in read_json(BUILD / "sources.json") if r["status"] == "captured"]
    with ProcessPoolExecutor() as ex:
        stats = list(ex.map(join_floor, [(r["fms_id"], r["level"]) for r in src], chunksize=4))
    write_json(BUILD / "join-report.json", stats)
    tot = defaultdict(int)
    for s in stats:
        tot["spaces"] += s["spaces"]
        tot["inventory"] += s["inventory"]
        tot["inventory_unmatched"] += s["inventory_unmatched"]
        tot["area_mismatch"] += s["area_mismatch"]
        for k, v in s["methods"].items():
            tot[k] += v
    print(dict(tot))
    print("scale fixes:", [(s["fms_id"], s["level"], s["scale_fix"]) for s in stats if s["scale_fix"] != 1])


if __name__ == "__main__":
    main()
