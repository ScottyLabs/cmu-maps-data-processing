"""Variant A input: a compact geometry summary of one captured floor.

usage: summarize_floor.py <floor_dir> <out.json>   (prints the text form to stdout)

Rooms come from the FMS_SELECT polygons in default.svg, labelled from A-AREA-IDEN
and the A-SPAC-IDEN-RMNO layer. Doors come from clustering the vertices of the door
layer (it is drawn as hatch triangles, so a cluster = one jamb; two aligned jambs =
one opening). If the floor has no door layer (~75% of the Nov 2026 capture), openings
are inferred from boundary segments shared between room polygons.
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


# --- rooms -------------------------------------------------------------
labels = [
    (float(x), float(y), name)
    for x, y, name in re.findall(r'<svg:text x="(-?[\d.]+)" y="(-?[\d.]+)"[^>]*>([^<]*)</svg:text>', group("A-AREA-IDEN"))
]
# room-number labels can also come from the RMNO layer (sometimes more than A-AREA-IDEN)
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
# each label -> smallest polygon containing it; a polygon may carry several labels (suites)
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


# --- doors / stairs / elevators: cluster layer vertices -----------------
def clusters(layer_file: Path, gap: float):
    if not layer_file.exists():
        return []
    pts = points(layer_file.read_text())
    pts = sorted(set(pts))
    parent = list(range(len(pts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    # sweep in x; link points within `gap`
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


def layer(pattern):
    for f in floor.glob("layer-*.svg"):
        if re.search(pattern, f.name.replace("ARCH%7C", "")):
            return f
    return floor / "missing"


jambs = [d for d in clusters(layer(r"A-DOOR"), 60) if d["points"] >= 6]
# a door is drawn as two jamb clusters on one wall line; merge each aligned pair into one opening
doors, used = [], set()
for i, a in enumerate(jambs):
    if i in used:
        continue
    best = None
    for j, b in enumerate(jambs):
        if j <= i or j in used:
            continue
        dist = math.dist(a["center"], b["center"])
        # jambs of one opening lie on one wall line (dx or dy ~ 0); spacing varies by drawing scale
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
doors.sort(key=lambda d: (d["center"][0], d["center"][1]))
for d in doors:
    d["inferred"] = False

# --- rooms-only mode: no door layer -> infer openings from shared room boundaries
HAS_DOOR_LAYER = layer(r"A-DOOR").exists()


def seg_dist(p, a, b):
    ax, ay = a
    bx, by = b
    vx, vy = bx - ax, by - ay
    L2 = vx * vx + vy * vy or 1
    t = max(0, min(1, ((p[0] - ax) * vx + (p[1] - ay) * vy) / L2))
    return math.dist(p, (ax + t * vx, ay + t * vy))


def shared_runs(poly_a, poly_b, tol=15, step=20):
    """Walk A's perimeter; return runs of points lying on B's boundary: [(length, mid)]."""
    edges_b = list(zip(poly_b, poly_b[1:] + poly_b[:1]))
    bx1 = min(p[0] for p in poly_b) - tol
    by1 = min(p[1] for p in poly_b) - tol
    bx2 = max(p[0] for p in poly_b) + tol
    by2 = max(p[1] for p in poly_b) + tol
    runs, cur = [], []
    for a, b in zip(poly_a, poly_a[1:] + poly_a[:1]):
        L = math.dist(a, b)
        n = max(1, int(L // step))
        for i in range(n + 1):
            t = i / n
            p = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
            on = (bx1 <= p[0] <= bx2 and by1 <= p[1] <= by2 and
                  any(seg_dist(p, e1, e2) <= tol for e1, e2 in edges_b))
            if on:
                cur.append(p)
            elif cur:
                runs.append(cur)
                cur = []
    if cur:
        runs.append(cur)
    out_runs = []
    for r in runs:
        if len(r) < 2:
            continue
        length = sum(math.dist(r[i], r[i + 1]) for i in range(len(r) - 1))
        out_runs.append((length, r[len(r) // 2]))
    return out_runs


if not HAS_DOOR_LAYER:
    named = [r for r in rooms if r["name"]]
    for i, A in enumerate(named):
        pa = [tuple(p) for p in A["polygon"]]
        ax1, ay1, ax2, ay2 = A["bbox"]
        for B in named[i + 1:]:
            bx1, by1, bx2, by2 = B["bbox"]
            if ax1 > bx2 + 15 or bx1 > ax2 + 15 or ay1 > by2 + 15 or by1 > ay2 + 15:
                continue
            runs = shared_runs(pa, [tuple(p) for p in B["polygon"]])
            if not runs:
                continue
            length, mid = max(runs)
            if length < 40:
                continue
            doors.append({"center": [round(mid[0]), round(mid[1])], "bbox": None, "points": 0,
                          "width": round(length), "inferred": True, "near_rooms": [A["name"], B["name"]]})
    doors.sort(key=lambda d: (d["center"][0], d["center"][1]))

stairs = clusters(layer(r"A-FLOR-STRS"), 120)
elevators = clusters(layer(r"A-FLOR-EVTR"), 120)

# which rooms does each door touch (bbox grown a little)?
for d in doors:
    if d.get("inferred"):
        continue
    x1, y1, x2, y2 = d["bbox"]
    touch = []
    for r in rooms:
        bx1, by1, bx2, by2 = r["bbox"]
        if x1 - 40 <= bx2 and x2 + 40 >= bx1 and y1 - 40 <= by2 and y2 + 40 >= by1:
            touch.append(r["name"])
    d["near_rooms"] = [t for t in touch if t]

summary = {"rooms": rooms, "doors": doors, "stairs": stairs, "elevators": elevators,
           "has_door_layer": HAS_DOOR_LAYER}
out.write_text(json.dumps(summary, indent=1))

print(f"ROOMS ({len(rooms)}): name centroid bbox area")
for r in sorted(rooms, key=lambda r: str(r["name"])):
    extra = (" also: " + ", ".join(f"{l['name']}@{l['at']}" for l in r["labels"])) if r["labels"] else ""
    print(f"  {str(r['name']):8} c={r['centroid']} bbox={r['bbox']} area={r['area']}{extra}")
mode = "from door layer" if HAS_DOOR_LAYER else "INFERRED from shared room boundaries (no door layer); width = shared length"
print(f"DOORS ({len(doors)}): center width near_rooms   ({mode})")
for d in doors:
    print(f"  {d['center']} w={d['width']} {d['near_rooms']}")
print(f"STAIRS ({len(stairs)}):", [s["bbox"] for s in stairs])
print(f"ELEVATORS ({len(elevators)}):", [e["bbox"] for e in elevators])
