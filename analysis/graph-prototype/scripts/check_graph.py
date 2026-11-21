"""Count graph edges that cross walls, plus connectivity.
usage: check_graph.py <floor_dir> <graph.json> [summary.json]
Walls come from the A-WALL layer(s); if the floor has none, room polygon boundaries
from the summary stand in. Crossings within 70 units of a door (real or inferred) are allowed."""

import json
import math
import re
import sys
from collections import defaultdict, deque
from pathlib import Path

floor = Path(sys.argv[1])
MIN_WALL = 25
g = json.loads(Path(sys.argv[2]).read_text())
nodes, edges = g["nodes"], g["edges"]
summary = json.loads(Path(sys.argv[3]).read_text()) if len(sys.argv) > 3 else {"doors": [], "rooms": []}
doors = [tuple(d["center"]) for d in summary["doors"]]

walls = []
for f in floor.glob("layer-*.svg"):
    if "A-WALL" not in f.name:
        continue
    for d in re.findall(r'd="([^"]+)"', f.read_text()):
        # arcs: keep only the endpoint (A rx,ry rot large sweep x,y -> L x,y)
        d = re.sub(r"A\s*-?[\d.]+,-?[\d.]+\s+-?[\d.]+\s+[01]\s+[01]\s+(-?[\d.]+,-?[\d.]+)", r"L \1", d)
        for sub in re.split(r"(?=M )", d):
            pts = [(float(x), float(y)) for x, y in re.findall(r"(-?[\d.]+),(-?[\d.]+)", sub)]
            segs = list(zip(pts, pts[1:]))
            if sub.strip().endswith("Z") and len(pts) > 2:
                segs.append((pts[-1], pts[0]))
            # drop column circles / arcs (many short segments) and jamb stubs
            walls += [(a, b) for a, b in segs if math.dist(a, b) >= MIN_WALL]
wall_source = "wall layer"
if not walls:
    wall_source = "room polygon boundaries (no wall layer)"
    for r in summary["rooms"]:
        poly = [tuple(p) for p in r["polygon"]]
        walls += [(a, b) for a, b in zip(poly, poly[1:] + poly[:1]) if math.dist(a, b) >= 1]


def near_door(p, q, r=70):
    """True if the wall segment p-q passes within r of a door centre (a legitimate opening)."""
    for dx, dy in doors:
        px, py, qx, qy = *p, *q
        vx, vy = qx - px, qy - py
        t = max(0, min(1, ((dx - px) * vx + (dy - py) * vy) / (vx * vx + vy * vy or 1)))
        if math.dist((px + t * vx, py + t * vy), (dx, dy)) <= r:
            return True
    return False


def cross(p1, p2, p3, p4):
    def o(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    d1, d2, d3, d4 = o(p3, p4, p1), o(p3, p4, p2), o(p1, p2, p3), o(p1, p2, p4)
    return d1 * d2 < 0 and d3 * d4 < 0


bad = []
for a, b in edges:
    pa, pb = (nodes[a]["x"], nodes[a]["y"]), (nodes[b]["x"], nodes[b]["y"])
    hits = sum(cross(pa, pb, w1, w2) and not near_door(w1, w2) for w1, w2 in walls)
    if hits:
        bad.append((a, b, hits))

adj = defaultdict(set)
for a, b in edges:
    adj[a].add(b)
    adj[b].add(a)
seen, comps = set(), []
for s in nodes:
    if s in seen:
        continue
    q, comp = deque([s]), []
    seen.add(s)
    while q:
        u = q.popleft()
        comp.append(u)
        for v in adj[u]:
            if v not in seen:
                seen.add(v)
                q.append(v)
    comps.append(comp)
comps.sort(key=len, reverse=True)

rooms = [k for k, v in nodes.items() if v.get("kind") == "room"]
print(f"{len(nodes)} nodes, {len(edges)} edges, {len(rooms)} rooms; walls = {len(walls)} segments from {wall_source}")
print(f"edges crossing walls: {len(bad)} / {len(edges)}")
for a, b, h in sorted(bad, key=lambda t: -t[2])[:20]:
    print(f"   {a} - {b}: {h} segment(s)")
print(f"components: {len(comps)} (largest {len(comps[0])}); stragglers: {[c for c in comps[1:]][:8]}")
