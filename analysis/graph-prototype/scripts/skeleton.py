"""Corridor centrelines from geometry: Voronoi medial axis, pruned, RDP-simplified.

usage: skeleton.py <summary.json> <intent.json> <spec.json> [--debug-svg out.svg]

intent.json is the model's (small) job: {"corridors": ["183", "182", ...],
"links": [[[x,y],[x,y]], ...] assumed walkable links, "extra_doors": [...], "skip_rooms": [...]}.
This script writes a full spec.json in the shape place_from_summary.py expects, with one
polyline per skeleton branch ("183#1", "183#2", ...) and junctions at branch points.

Needs shapely (run inside the maps repo's dataflow environment).
"""

import json
import math
import sys
from collections import defaultdict

from shapely.geometry import LineString, MultiPoint, Point, Polygon
from shapely.ops import voronoi_diagram

summary = json.load(open(sys.argv[1]))
intent = json.load(open(sys.argv[2]))
out = sys.argv[3]
debug = sys.argv[5] if len(sys.argv) > 5 and sys.argv[4] == "--debug-svg" else None

rooms = {r["name"]: r for r in summary["rooms"] if r["name"]}

STEP = 25          # boundary sampling step (drawing units)
RDP_FRAC = 0.25    # RDP tolerance as a fraction of corridor width
PRUNE_FRAC = 2.0   # leaf branches shorter than this x width are recesses/corners, not corridor
MERGE_FRAC = 0.35  # skeleton vertices closer than this x width collapse to one (removes knots)


def rdp(pts, tol):
    if len(pts) < 3:
        return pts

    def dist(p, a, b):
        ax, ay = a
        bx, by = b
        vx, vy = bx - ax, by - ay
        L2 = vx * vx + vy * vy or 1
        t = max(0, min(1, ((p[0] - ax) * vx + (p[1] - ay) * vy) / L2))
        return math.dist(p, (ax + t * vx, ay + t * vy))

    dmax, idx = 0, 0
    for i in range(1, len(pts) - 1):
        d = dist(pts[i], pts[0], pts[-1])
        if d > dmax:
            dmax, idx = d, i
    if dmax > tol:
        return rdp(pts[: idx + 1], tol)[:-1] + rdp(pts[idx:], tol)
    return [pts[0], pts[-1]]


def skeleton(poly: Polygon):
    """Medial-axis approximation of a polygon -> (segments inside, width estimate)."""
    poly = poly.buffer(0)
    if poly.geom_type == "MultiPolygon":
        poly = max(poly.geoms, key=lambda g: g.area)
    boundary = poly.boundary
    pts = []
    for line in getattr(boundary, "geoms", [boundary]):
        L = line.length
        n = max(4, int(L // STEP))
        pts += [line.interpolate(i / n, normalized=True) for i in range(n)]
    vor = voronoi_diagram(MultiPoint(pts), edges=True)  # GeometryCollection of MultiLineString
    inner = poly.buffer(-1)
    segs = []
    lines = []
    for g in vor.geoms:
        lines += list(getattr(g, "geoms", [g]))
    for line in lines:
        cs = list(line.coords)
        for (x1, y1), (x2, y2) in zip(cs, cs[1:]):
            if inner.contains(Point(x1, y1)) and inner.contains(Point(x2, y2)):
                segs.append(((round(x1, 1), round(y1, 1)), (round(x2, 1), round(y2, 1))))
    # width estimate: 2 x median distance from skeleton vertices to the boundary
    ds = sorted(boundary.distance(Point(a)) for a, _ in segs)
    width = 2 * ds[len(ds) // 2] if ds else 100
    return segs, width


def merge_close(segs, radius):
    """Snap skeleton vertices closer than `radius` to one point (kills tiny cycles/knots)."""
    # greedy, non-transitive: a cluster is everything within `radius` of its seed, so a long
    # chain is coarsened into consecutive clusters (topology kept) while a knot smaller
    # than 2*radius collapses to one point
    pts = sorted({p for s in segs for p in s})
    rep = {}
    for i, seed in enumerate(pts):
        if seed in rep:
            continue
        members = [seed]
        j = i + 1
        while j < len(pts) and pts[j][0] - seed[0] <= radius:
            if pts[j] not in rep and math.dist(pts[j], seed) <= radius:
                members.append(pts[j])
            j += 1
        cx = sum(p[0] for p in members) / len(members)
        cy = sum(p[1] for p in members) / len(members)
        for p in members:
            rep[p] = (round(cx, 1), round(cy, 1))
    out = set()
    for a, b in segs:
        a2, b2 = rep[a], rep[b]
        if a2 != b2:
            out.add(tuple(sorted((a2, b2))))
    return list(out)


def prune_and_chain(segs, width):
    segs = merge_close(segs, MERGE_FRAC * width)
    adj = defaultdict(set)
    for a, b in segs:
        adj[a].add(b)
        adj[b].add(a)

    def chains():
        """split the skeleton graph into chains between junction (deg>=3) / leaf (deg 1) nodes"""
        key = {n for n, nb in adj.items() if len(nb) != 2}
        seen = set()
        result = []
        for s in key:
            for nb in adj[s]:
                if (s, nb) in seen:
                    continue
                chain, prev, cur = [s], s, nb
                seen.add((s, nb))
                while cur not in key:
                    chain.append(cur)
                    nxt = next(x for x in adj[cur] if x != prev)
                    prev, cur = cur, nxt
                chain.append(cur)
                seen.add((cur, prev))
                result.append(chain)
        # pure cycles with no key node
        for n in adj:
            if n not in key and not any(n in c for c in result):
                chain, prev, cur = [n], None, n
                while True:
                    nxt = next(x for x in adj[cur] if x != prev)
                    chain.append(nxt)
                    prev, cur = cur, nxt
                    if cur == n:
                        break
                result.append(chain)
                break
        return result

    def length(chain):
        return sum(math.dist(a, b) for a, b in zip(chain, chain[1:]))

    # prune short leaf branches repeatedly (door recesses, columns, corners)
    while True:
        removed = False
        for chain in chains():
            leaf_end = len(adj[chain[0]]) == 1 or len(adj[chain[-1]]) == 1
            if leaf_end and length(chain) < PRUNE_FRAC * width and len(adj) > 3:
                for a, b in zip(chain, chain[1:]):
                    adj[a].discard(b)
                    adj[b].discard(a)
                for n in chain:
                    if not adj[n]:
                        del adj[n]
                removed = True
                break
        if not removed:
            break
    return [rdp(c, RDP_FRAC * width) for c in chains()]


spec = {"corridors": {}, "junctions": [], "junction_tol": 5, "extra_doors": intent.get("extra_doors", []),
        "skip_rooms": intent.get("skip_rooms", []), "_comment": "generated by skeleton.py from intent.json"}
svg_parts = []


def corridor_polygons(name):
    """A corridor room's polygon, or for __OPEN__ the outline minus every named room."""
    if name != "__OPEN__":
        return [Polygon([tuple(p) for p in rooms[name]["polygon"]])]
    from shapely.ops import unary_union
    outline = Polygon([tuple(p) for p in summary["outline"]]).buffer(0)
    blocks = unary_union([Polygon([tuple(p) for p in r["polygon"]]).buffer(0) for r in rooms.values()])
    open_space = outline.difference(blocks)
    parts = list(getattr(open_space, "geoms", [open_space]))
    big = [p for p in parts if p.area >= 0.02 * outline.area]
    return big or parts[:1]


for name in intent["corridors"]:
    segs, width = [], 0
    for poly in corridor_polygons(name):
        s, w = skeleton(poly)
        segs += s
        width = max(width, w)
    chains = prune_and_chain(segs, width)
    ends = defaultdict(int)
    for i, c in enumerate(chains, 1):
        spec["corridors"][f"{name}#{i}"] = [[round(x), round(y)] for x, y in c]
        ends[c[0]] += 1
        ends[c[-1]] += 1
        svg_parts.append(" ".join(f"{x},{-y}" for x, y in c))
    spec["junctions"] += [[round(x), round(y)] for (x, y), k in ends.items() if k >= 2]
    print(f"{name}: width~{width:.0f}, {len(segs)} voronoi edges -> {len(chains)} branches, "
          f"{sum(len(c) for c in chains)} vertices")
for i, (a, b) in enumerate(intent.get("links", []), 1):
    spec["corridors"][f"LINK#{i}"] = [a, b]
    spec["junctions"] += [a, b]

json.dump(spec, open(out, "w"), indent=1)
print(f"spec: {len(spec['corridors'])} polylines, {len(spec['junctions'])} junctions -> {out}")
