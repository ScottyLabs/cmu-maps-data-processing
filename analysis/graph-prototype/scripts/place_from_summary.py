"""Build a graph from a floor summary + a corridor spec (the judgment part).

usage: place_from_summary.py <summary.json> <spec.json> <graph.json>

spec = {"corridors": {name: [[x,y],...] polyline}, "junctions": [[x,y], ...],
        "extra_doors": [{"center":[x,y], "near_rooms":[...]}], "skip_rooms": [...]}
A corridor key is a room name, optionally with a "#part" suffix when one corridor room
needs several centreline segments ("3350#south"); a key naming no room (e.g. "BRIDGE")
is an assumed walkable link. Each door touching exactly one corridor is projected onto
that corridor's centreline (hall node), with a door node and the room's centroid node.
Doors between two non-corridor rooms link the rooms. Junction points are projected onto
every corridor within reach and linked, so corridors connect.
"""

import json
import math
import sys
from collections import defaultdict

summary = json.load(open(sys.argv[1]))
spec = json.load(open(sys.argv[2]))
out = sys.argv[3]

rooms = {r["name"]: r for r in summary["rooms"] if r["name"]}
corridors = spec["corridors"]
room_keys = defaultdict(list)
for k in corridors:
    room_keys[k.split("#")[0]].append(k)
corridor_names = set(room_keys)
doors = summary["doors"] + spec.get("extra_doors", [])
skip = set(spec.get("skip_rooms", []))

nodes, edges = {}, []
counter = {}


def nid(prefix):
    counter[prefix] = counter.get(prefix, 0) + 1
    return f"{prefix}{counter[prefix]}"


def add(id_, x, y, kind):
    nodes[id_] = {"x": round(x), "y": round(y), "kind": kind}
    return id_


def link(a, b):
    if a != b and [a, b] not in edges and [b, a] not in edges:
        edges.append([a, b])


def project(poly, p):
    """closest point on polyline -> (dist, arc_length, (x,y))"""
    best, arc = None, 0.0
    for (x1, y1), (x2, y2) in zip(poly, poly[1:]):
        vx, vy = x2 - x1, y2 - y1
        L = math.hypot(vx, vy) or 1
        t = max(0, min(1, ((p[0] - x1) * vx + (p[1] - y1) * vy) / (L * L)))
        q = (x1 + t * vx, y1 + t * vy)
        d = math.dist(p, q)
        if best is None or d < best[0]:
            best = (d, arc + t * L, q)
        arc += L
    return best


halls = {c: [] for c in corridors}  # corridor key -> [(arc, node_id)]
MAX_REACH = spec.get("max_reach", 700)


def hall_node(corridor, p):
    d, arc, q = project(corridors[corridor], p)
    if d > MAX_REACH:
        return None
    for a, h in halls[corridor]:
        if abs(a - arc) < 40:
            return h
    h = add(nid("H"), *q, "hall")
    halls[corridor].append((arc, h))
    return h


def room_node(name):
    rid = f"R{name}"
    if rid not in nodes:
        c = rooms[name]["centroid"]
        kind = "stair" if name.startswith(("S", "OTB")) else "room"
        add(rid, c[0], c[1], kind)
    return rid


# 1. junctions: link the polylines that pass through each junction point
JUNCTION_TOL = spec.get("junction_tol", 400)  # hand-written specs are approximate; skeletons exact
for p in spec.get("junctions", []):
    keys = [c for c in corridors if project(corridors[c], p)[0] <= JUNCTION_TOL]
    hs = [hall_node(c, p) for c in keys]
    hs = [h for h in hs if h]
    for a in hs:
        for b in hs:
            link(a, b)

# 2. doors
unplaced = []
for d in doors:
    # corridor keys may name non-room space ("__OPEN__", "BRIDGE"); keep those too
    near = [r for r in d.get("near_rooms", []) if (r in rooms or r in corridor_names) and r not in skip]
    cs = [r for r in near if r in corridor_names]
    rs = [r for r in near if r not in corridor_names]
    p = tuple(d["center"])
    if cs and rs:
        # pick the corridor polyline (any key of any touching corridor room) nearest the door
        keys = [k for r in cs for k in room_keys[r]]
        c = min(keys, key=lambda k: project(corridors[k], p)[0])
        h = hall_node(c, p)
        if h is None:
            unplaced.append(d)
            continue
        dn = add(nid("D"), *p, "door")
        link(h, dn)
        # the room the door serves: nearest centroid among candidates
        # (known weakness: picks a small room nested inside a big one; see the spec doc)
        r = min(rs, key=lambda r: math.dist(p, rooms[r]["centroid"]))
        link(dn, room_node(r))
    elif len(rs) >= 2:
        dn = add(nid("D"), *p, "door")
        rs2 = sorted(rs, key=lambda r: math.dist(p, rooms[r]["centroid"]))[:2]
        for r in rs2:
            link(dn, room_node(r))
    elif len(cs) >= 2:
        hs = [hall_node(min(room_keys[r], key=lambda k: project(corridors[k], p)[0]), p) for r in cs]
        hs = [h for h in hs if h]
        for a in hs:
            for b in hs:
                link(a, b)
    else:
        unplaced.append(d)

# 3. chain hall nodes along each corridor, inserting polyline vertices as turn nodes
for c, poly in corridors.items():
    arc = 0.0
    for (x1, y1), (x2, y2) in zip(poly, poly[1:]):
        if not any(abs(a - arc) < 40 for a, _ in halls[c]):
            halls[c].append((arc, add(nid("T"), x1, y1, "hall")))
        arc += math.hypot(x2 - x1, y2 - y1)
    if not any(abs(a - arc) < 40 for a, _ in halls[c]):
        halls[c].append((arc, add(nid("T"), *poly[-1], "hall")))
    chain = [h for _, h in sorted(halls[c])]
    for a, b in zip(chain, chain[1:]):
        link(a, b)

missing = [r for r in rooms if r not in skip and f"R{r}" not in nodes and r not in corridor_names]
json.dump({"variant": "A via corridor spec", "nodes": nodes, "edges": edges,
           "unplaced_doors": [d["center"] for d in unplaced], "rooms_missing": missing}, open(out, "w"), indent=1)
print(f"{len(nodes)} nodes, {len(edges)} edges; rooms missing: {missing}; unplaced doors: {len(unplaced)}")
