"""Variant A input: a compact geometry summary of one captured floor.

usage: summarize_floor.py <floor_dir> <out.json>   (prints the text form to stdout)

Rooms come from the FMS_SELECT polygons in default.svg, labelled from A-AREA-IDEN
and the A-SPAC-IDEN-RMNO layer. Doors come from clustering the vertices of the door
layer (it is drawn as hatch triangles, so a cluster = one jamb; two aligned jambs =
one opening). Openings are inferred from boundary segments shared between room
polygons when the floor has no door layer (~75% of the Nov 2026 capture) and for any
room the door layer gave no door for. The exterior outline (A-SPAC-EXTR) is kept so
that un-roomed open space (a garage deck, an atrium) can be used as a corridor.
"""

import json
import math
import re
import sys
from pathlib import Path

floor = Path(sys.argv[1])
out = Path(sys.argv[2])
text = (floor / "default.svg").read_text()


def group(name: str) -> str:
    m = re.search(rf'<svg:g[^>]*id="{re.escape(name)}"', text)
    if not m:
        return ""
    rest = text[m.end():]
    nxt = re.search(r'<svg:g[^>]*id="', rest)
    return rest[: nxt.start()] if nxt else rest


def points(d: str) -> list[tuple[float, float]]:
    # arcs (rounded corners, door swings): keep only the endpoint
    d = re.sub(r"A\s*-?[\d.]+,-?[\d.]+\s+-?[\d.]+\s+[01]\s+[01]\s+(-?[\d.]+,-?[\d.]+)", r"L \1", d)
    return [(float(x), float(y)) for x, y in re.findall(r"(-?[\d.]+),(-?[\d.]+)", d)]


def rings(d: str) -> list[list[tuple[float, float]]]:
    return [points(sub) for sub in re.split(r"(?=M )", d) if sub.strip()]


def area_centroid(ring):
    a = cx = cy = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        cross = x1 * y2 - x2 * y1
        a += cross
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    if abs(a) < 1e-9:
        xs, ys = zip(*ring)
        return 0.0, (sum(xs) / len(xs), sum(ys) / len(ys))
    a /= 2
    return abs(a), (cx / (6 * a), cy / (6 * a))


def inside(pt, ring):
    x, y = pt
    hit = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


def layer(pattern):
    for f in floor.glob("layer-*.svg"):
        if re.search(pattern, f.name.replace("ARCH%7C", "")):
            return f
    return floor / "missing"


# --- rooms -------------------------------------------------------------
labels = [
    (float(x), float(y), name)
    for x, y, name in re.findall(r'<svg:text x="(-?[\d.]+)" y="(-?[\d.]+)"[^>]*>([^<]*)</svg:text>', group("A-AREA-IDEN"))
]
rmno = floor / "layer-A-SPAC-IDEN-RMNO.svg"
if rmno.exists():
    for x, y, name in re.findall(r'<svg:text x="(-?[\d.]+)" y="(-?[\d.]+)"[^>]*>([^<]*)</svg:text>', rmno.read_text()):
        if name not in {n for _, _, n in labels}:
            labels.append((float(x), float(y), name))

polys = []
for d in dict.fromkeys(re.findall(r'<svg:path d="([^"]+)"', group("FMS_SELECT"))):
    outer = max(rings(d), key=len)
    area, c = area_centroid(outer)
    polys.append((outer, area, c))
owner = {}
for lx, ly, name in labels:
    hits = [(a, i) for i, (outer, a, _) in enumerate(polys) if inside((lx, ly), outer)]
    if hits:
        owner.setdefault(min(hits)[1], []).append((name, lx, ly))
rooms = []
for i, (outer, area, c) in enumerate(polys):
    names = owner.get(i, [])
    xs, ys = zip(*outer)
    rooms.append({
        "name": names[0][0] if names else None,
        "labels": [{"name": n, "at": [round(x), round(y)]} for n, x, y in names[1:]],
        "centroid": [round(c[0]), round(c[1])],
        "bbox": [round(min(xs)), round(min(ys)), round(max(xs)), round(max(ys))],
        "area": round(area),
        "polygon": [[round(x), round(y)] for x, y in outer],
    })
named = [r for r in rooms if r["name"]]

# --- exterior outline (largest ring of the A-SPAC-EXTR layer) -----------
outline = None
ext = layer(r"^layer-A-SPAC-EXTR\.svg$")
if ext.exists():
    best = None
    for d in re.findall(r'd="([^"]+)"', ext.read_text()):
        for ring in rings(d):
            if len(ring) >= 3:
                a, _ = area_centroid(ring)
                if best is None or a > best[0]:
                    best = (a, ring)
    if best:
        outline = [[round(x), round(y)] for x, y in best[1]]


# --- doors from the door layer: cluster vertices, pair aligned jambs ------
def clusters(layer_file: Path, gap: float):
    if not layer_file.exists():
        return []
    pts = sorted(set(points(layer_file.read_text())))
    parent = list(range(len(pts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, (x, y) in enumerate(pts):
        j = i + 1
        while j < len(pts) and pts[j][0] - x <= gap:
            if abs(pts[j][1] - y) <= gap:
                parent[find(i)] = find(j)
            j += 1
    groups = {}
    for i, p in enumerate(pts):
        groups.setdefault(find(i), []).append(p)
    result = []
    for g in groups.values():
        xs, ys = zip(*g)
        result.append({
            "center": [round(sum(xs) / len(xs)), round(sum(ys) / len(ys))],
            "bbox": [round(min(xs)), round(min(ys)), round(max(xs)), round(max(ys))],
            "points": len(g),
        })
    return sorted(result, key=lambda r: (r["center"][0], r["center"][1]))


HAS_DOOR_LAYER = layer(r"A-DOOR").exists()
jambs = [d for d in clusters(layer(r"A-DOOR"), 60) if d["points"] >= 6]
doors, used = [], set()
for i, a in enumerate(jambs):
    if i in used:
        continue
    best = None
    for j, b in enumerate(jambs):
        if j <= i or j in used:
            continue
        dist = math.dist(a["center"], b["center"])
        aligned = abs(a["center"][0] - b["center"][0]) < 25 or abs(a["center"][1] - b["center"][1]) < 25
        if aligned and 70 <= dist <= 200 and (best is None or dist < best[0]):
            best = (dist, j)
    if best:
        b = jambs[best[1]]
        used.add(best[1])
        x1, y1, x2, y2 = (min(a["bbox"][0], b["bbox"][0]), min(a["bbox"][1], b["bbox"][1]),
                          max(a["bbox"][2], b["bbox"][2]), max(a["bbox"][3], b["bbox"][3]))
        doors.append({"center": [round((a["center"][0] + b["center"][0]) / 2), round((a["center"][1] + b["center"][1]) / 2)],
                      "bbox": [x1, y1, x2, y2], "points": a["points"] + b["points"], "width": round(best[0])})
    else:
        doors.append({**a, "width": None})
for d in doors:
    d["inferred"] = False
    x1, y1, x2, y2 = d["bbox"]
    touch = []
    for r in rooms:
        bx1, by1, bx2, by2 = r["bbox"]
        if x1 - 40 <= bx2 and x2 + 40 >= bx1 and y1 - 40 <= by2 and y2 + 40 >= by1:
            touch.append(r["name"])
    d["near_rooms"] = [t for t in touch if t]
doored = {n for d in doors for n in d["near_rooms"]}


# --- inferred openings from shared room boundaries ------------------------
def seg_dist(p, a, b):
    ax, ay = a
    bx, by = b
    vx, vy = bx - ax, by - ay
    L2 = vx * vx + vy * vy or 1
    t = max(0, min(1, ((p[0] - ax) * vx + (p[1] - ay) * vy) / L2))
    return math.dist(p, (ax + t * vx, ay + t * vy))


def perimeter_samples(poly, step=20):
    for a, b in zip(poly, poly[1:] + poly[:1]):
        L = math.dist(a, b)
        n = max(1, int(L // step))
        for i in range(n + 1):
            t = i / n
            yield (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))


def near_ring(p, ring, bb, tol):
    if not (bb[0] - tol <= p[0] <= bb[2] + tol and bb[1] - tol <= p[1] <= bb[3] + tol):
        return False
    return any(seg_dist(p, e1, e2) <= tol for e1, e2 in zip(ring, ring[1:] + ring[:1]))


def runs_where(poly, pred):
    """split A's perimeter samples into maximal runs where pred holds -> [(length, mid)]"""
    runs, cur = [], []
    for p in perimeter_samples(poly):
        if pred(p):
            cur.append(p)
        elif cur:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    out_runs = []
    for r in runs:
        if len(r) >= 2:
            out_runs.append((sum(math.dist(r[i], r[i + 1]) for i in range(len(r) - 1)), r[len(r) // 2]))
    return out_runs


TOL = 15
rings_by_name = {r["name"]: ([tuple(p) for p in r["polygon"]], r["bbox"]) for r in named}
targets = named if not HAS_DOOR_LAYER else [r for r in named if r["name"] not in doored]
done_pairs = set()
for A in targets:
    pa, ba = rings_by_name[A["name"]]
    for B in named:
        if B is A or frozenset((A["name"], B["name"])) in done_pairs:
            continue
        pb, bb = rings_by_name[B["name"]]
        if ba[0] > bb[2] + TOL or bb[0] > ba[2] + TOL or ba[1] > bb[3] + TOL or bb[1] > ba[3] + TOL:
            continue
        runs = runs_where(pa, lambda p: near_ring(p, pb, bb, TOL))
        if not runs:
            continue
        length, mid = max(runs)
        if length < 40:
            continue
        done_pairs.add(frozenset((A["name"], B["name"])))
        doors.append({"center": [round(mid[0]), round(mid[1])], "bbox": None, "points": 0,
                      "width": round(length), "inferred": True, "near_rooms": [A["name"], B["name"]]})

# openings from each room onto un-roomed open space ("__OPEN__": outline minus rooms),
# for floors where circulation is not drawn as a room (garage decks, atriums)
if outline:
    oring = [tuple(p) for p in outline]
    xs, ys = zip(*oring)
    obb = (min(xs), min(ys), max(xs), max(ys))
    for A in named:
        pa, ba = rings_by_name[A["name"]]
        others = [(n, rings_by_name[n]) for n in rings_by_name if n != A["name"]]

        def free(p):
            if near_ring(p, oring, obb, TOL):
                return False
            return not any(near_ring(p, pr, bb, TOL) for _, (pr, bb) in others)

        runs = runs_where(pa, free)
        if runs:
            length, mid = max(runs)
            if length >= 40:
                doors.append({"center": [round(mid[0]), round(mid[1])], "bbox": None, "points": 0,
                              "width": round(length), "inferred": True, "near_rooms": [A["name"], "__OPEN__"]})
doors.sort(key=lambda d: (d["center"][0], d["center"][1]))

stairs = clusters(layer(r"A-FLOR-STRS"), 120)
elevators = clusters(layer(r"A-FLOR-EVTR"), 120)

summary = {"rooms": rooms, "doors": doors, "stairs": stairs, "elevators": elevators,
           "has_door_layer": HAS_DOOR_LAYER, "outline": outline}
out.write_text(json.dumps(summary, indent=1))

print(f"ROOMS ({len(rooms)}): name centroid bbox area")
for r in sorted(rooms, key=lambda r: str(r["name"])):
    extra = (" also: " + ", ".join(f"{l['name']}@{l['at']}" for l in r["labels"])) if r["labels"] else ""
    print(f"  {str(r['name']):8} c={r['centroid']} bbox={r['bbox']} area={r['area']}{extra}")
n_inf = sum(d["inferred"] for d in doors)
print(f"DOORS ({len(doors)}, {len(doors) - n_inf} from door layer, {n_inf} inferred): center width near_rooms [inferred=*]")
for d in doors:
    print(f"  {d['center']} w={d['width']} {d['near_rooms']}{' *' if d['inferred'] else ''}")
print(f"STAIRS ({len(stairs)}):", [s["bbox"] for s in stairs])
print(f"ELEVATORS ({len(elevators)}):", [e["bbox"] for e in elevators])
print("OUTLINE:", "yes" if outline else "no")
