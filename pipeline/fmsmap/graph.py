"""Stage 5: navigation graph.

Indoor topology is derived from geometry and is explicit about its evidence:
  door      a door symbol (A-DOOR layer) sits on the wall shared by two spaces
  open      two circulation spaces touch (no door needed)
  inferred  a room touches a circulation space but the capture has no door layer
  suite     a room reachable only through another room (longest shared wall)
Vertical edges join stairs / elevator spaces that overlap between consecutive floors.
Building entrances reuse the OSM entrance nodes of the outdoor network.
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np
from shapely.geometry import LineString, MultiPoint, Point
from shapely.ops import nearest_points
from shapely.strtree import STRtree

from .common import floor_sort_key, stable_id

WALK = {"Corridor", "Vestibule", "Ramp"}
VERTICAL = {"Stairs", "Elevator"}
BLOCKED = {"Inaccessible"}
WALL = 0.5          # max gap between two spaces that share a wall (m)
MIN_SHARED = 0.8    # min shared wall length for an inferred opening (m)


def _shared(a, b):
    """(length, portal point) of the wall stretch shared by polygons a and b."""
    seg = a.boundary.intersection(b.buffer(WALL))
    if seg.is_empty:
        return 0.0, None
    parts = [g for g in getattr(seg, "geoms", [seg]) if g.geom_type == "LineString" and g.length > 0]
    if not parts:
        return 0.0, None
    best = max(parts, key=lambda g: g.length)
    mid = best.interpolate(0.5, normalized=True)
    other = nearest_points(mid, b)[1]
    return sum(p.length for p in parts), Point((mid.x + other.x) / 2, (mid.y + other.y) / 2)


def _walk_samples(poly, limit=40):
    """Interior sample points of a circulation polygon (coarse skeleton)."""
    inner = poly.buffer(-0.45)
    if inner.is_empty:
        return [poly.representative_point()]
    x0, y0, x1, y1 = inner.bounds
    step = max(2.5, math.sqrt(max(inner.area, 1) / limit))
    pts = []
    for x in np.arange(x0 + step / 2, x1, step):
        for y in np.arange(y0 + step / 2, y1, step):
            p = Point(x, y)
            if inner.contains(p):
                pts.append(p)
    return pts or [inner.representative_point()]


def room_links(rooms, geom, door_pts):
    """Accepted links between the floor's spaces: {(i, j): (kind, portal point, shared length)}."""
    ids = [rid for rid in rooms if rooms[rid]["type"] not in BLOCKED]
    polys = [geom[r] for r in ids]
    types = [rooms[r]["type"] for r in ids]
    tree = STRtree(polys)
    has_doors = door_pts is not None and len(door_pts) > 20
    dtree = STRtree(door_pts) if has_doors else None
    links = {}   # (i, j) -> (kind, portal point, shared length)
    for i, p in enumerate(polys):
        for j in tree.query(p.buffer(WALL)):
            j = int(j)
            if j <= i:
                continue
            q = polys[j]
            if p.distance(q) > WALL:
                continue
            length, portal = _shared(p, q)
            if portal is None:
                continue
            wi, wj = types[i] in WALK, types[j] in WALK
            door = None
            if has_doors:
                zone = p.buffer(0.7).intersection(q.buffer(0.7))
                hits = [door_pts[int(k)] for k in dtree.query(zone) if zone.contains(door_pts[int(k)])]
                if len(hits) >= 2:
                    door = MultiPoint(hits).centroid
            if wi and wj and length >= 0.6:
                links[(i, j)] = ("open", portal, length)
            elif door is not None:
                links[(i, j)] = ("door", door, length)
            elif (wi or wj) and length >= MIN_SHARED:
                # with a door layer present this is only a fallback for rooms no door reaches
                links[(i, j)] = ("inferred" if not has_doors else "fallback", portal, length)
            elif length >= MIN_SHARED:
                links[(i, j)] = ("candidate", portal, length)   # room-room, used for suites only
    accepted = {k: v for k, v in links.items() if v[0] in ("open", "door", "inferred")}
    reach = set()
    for (i, j) in accepted:
        reach.update((i, j))
    reach.update(i for i, t in enumerate(types) if t in WALK)
    if not reach and ids:
        # no circulation space on this floor: grow from the vertical cores, else the best-connected room
        seeds = [i for i, t in enumerate(types) if t in VERTICAL]
        if not seeds:
            deg = defaultdict(float)
            for (i, j), v in links.items():
                deg[i] += v[2]; deg[j] += v[2]
            seeds = [max(deg, key=deg.get)] if deg else []
        reach.update(seeds)
    # rooms no accepted link reaches attach through their longest shared wall
    changed = True
    while changed:
        changed = False
        best = {}
        for (i, j), v in links.items():
            if (i, j) in accepted:
                continue
            for a, b in ((i, j), (j, i)):
                if a not in reach and b in reach and (a not in best or v[2] > best[a][1][2]):
                    best[a] = ((i, j), v)
        for a, (k, v) in best.items():
            accepted[k] = ("inferred" if v[0] == "fallback" else "suite", v[1], v[2])
            reach.add(a)
            changed = True
    return ids, polys, types, accepted


def floor_graph(code, level, rooms, geom, door_pts):
    """Build nodes/edges for one floor. Returns (nodes, edges, stats)."""
    ids, polys, types, accepted = room_links(rooms, geom, door_pts)
    has_doors = door_pts is not None and len(door_pts) > 20

    nodes, edges = {}, defaultdict(dict)

    def add_node(rid, pt, kind):
        nid = stable_id("node", rid, kind, f"{pt.x:.2f},{pt.y:.2f}")
        nodes[nid] = (rid, pt.x, pt.y)
        return nid

    def add_edge(a, b, extra=None):
        if a == b:
            return
        d = math.dist(nodes[a][1:], nodes[b][1:])
        edges[a][b] = (d, extra)
        edges[b][a] = (d, extra)

    room_node = {}
    walk_nodes = defaultdict(list)
    for i, rid in enumerate(ids):
        if types[i] in WALK:
            for pt in _walk_samples(polys[i]):
                walk_nodes[i].append(add_node(rid, pt, "walk"))
        else:
            room_node[i] = add_node(rid, polys[i].representative_point(), "room")
    stats = defaultdict(int)
    for (i, j), (kind, portal, _len) in accepted.items():
        stats[kind] += 1
        owner = i if types[i] in WALK else (j if types[j] in WALK else i)
        pn = add_node(ids[owner], portal, f"portal-{ids[i][:8]}-{ids[j][:8]}")
        for k in (i, j):
            if k in room_node:
                add_edge(room_node[k], pn)
            else:
                walk_nodes[k].append(pn)
    # circulation interiors: visibility edges between samples and portals
    for i, nl in walk_nodes.items():
        nl = list(dict.fromkeys(nl))
        if len(nl) < 2:
            continue
        zone = polys[i].buffer(0.6)
        pts = np.array([nodes[n][1:] for n in nl])
        comp = list(range(len(nl)))

        def find(a):
            while comp[a] != a:
                comp[a] = comp[comp[a]]
                a = comp[a]
            return a

        for a in range(len(nl)):
            d = np.linalg.norm(pts - pts[a], axis=1)
            for b in np.argsort(d)[1:8]:
                b = int(b)
                if d[b] > 25:
                    break
                if zone.contains(LineString([pts[a], pts[b]])):
                    add_edge(nl[a], nl[b])
                    comp[find(a)] = find(b)
        # join leftover components by their closest pair (flagged in stats)
        roots = {find(a) for a in range(len(nl))}
        while len(roots) > 1:
            r0 = next(iter(roots))
            ina = [a for a in range(len(nl)) if find(a) == r0]
            outa = [a for a in range(len(nl)) if find(a) != r0]
            dm = np.linalg.norm(pts[ina][:, None, :] - pts[outa][None, :, :], axis=2)
            ia, ib = np.unravel_index(np.argmin(dm), dm.shape)
            add_edge(nl[ina[ia]], nl[outa[ib]])
            comp[find(ina[ia])] = find(outa[ib])
            stats["forced_walk_join"] += 1
            roots = {find(a) for a in range(len(nl))}
    stats["door_layer"] = int(has_doors)
    stats["isolated_rooms"] = sum(1 for i, n in room_node.items() if not edges.get(n))
    return nodes, edges, dict(stats), {ids[i]: n for i, n in room_node.items()}, \
        {ids[i]: nl for i, nl in walk_nodes.items()}


def vertical_edges(code, levels, rooms_by_level, geom, room_nodes, walk_nodes, xy):
    """Stairs/elevator connections between floors.

    Yields (node a, node b, dist, type, level a, level b, evidence). Evidence is
    "overlap" when the same kind of space overlaps on the next floor, or "landing" when
    the stair/elevator has no counterpart there and is joined to the circulation space
    under/over it (FMS often records a stair on one floor only).
    """
    order = sorted(levels, key=floor_sort_key)
    out = []
    for kind in sorted(VERTICAL):
        cost = 8.0 if kind == "Stairs" else 3.0
        per = {lv: [r for r, rec in rooms_by_level[lv].items() if rec["type"] == kind and r in room_nodes] for lv in order}
        linked = set()
        for idx, lv in enumerate(order):
            for rid in per[lv]:
                a = geom[rid]
                for nxt in order[idx + 1: idx + 4]:
                    hit = None
                    for r2 in per[nxt]:
                        b = geom[r2]
                        if a.intersection(b).area > 0.3 * min(a.area, b.area) or a.centroid.distance(b.centroid) < 1.5:
                            hit = r2
                            break
                    if hit:
                        steps = order.index(nxt) - idx
                        out.append((room_nodes[rid], room_nodes[hit], cost * steps, kind, lv, nxt, "overlap"))
                        linked.add((rid, "up")); linked.add((hit, "down"))
                        break
        for idx, lv in enumerate(order):
            for rid in per[lv]:
                a = geom[rid]
                c = a.centroid
                for direction, j in (("up", idx + 1), ("down", idx - 1)):
                    if (rid, direction) in linked or not 0 <= j < len(order):
                        continue
                    nxt = order[j]
                    best = None
                    for r2, rec in rooms_by_level[nxt].items():
                        if rec["type"] in WALK and r2 in walk_nodes and geom[r2].distance(c) < 2.5:
                            for n in walk_nodes[r2]:
                                d = math.dist(xy[n], (c.x, c.y))
                                if best is None or d < best[0]:
                                    best = (d, n)
                    if best and best[0] < 12:
                        la, lb = lv, nxt
                        out.append((room_nodes[rid], best[1], cost + best[0], kind, la, lb, "landing"))
    return out


def repair_vertical(code, rooms_by_level, geom, room_nodes, walk_nodes, linked_pairs, xy=None):
    """Join consecutive floors that no stair/elevator edge connects.

    Uses the best-stacked pair of small circulation spaces (corridor, stairs, elevator,
    vestibule) on the two floors: overlap at least half of the smaller one. These are
    reported as inferred vertical links, not verified stairs. Within each space the link
    uses the node nearest the area where the two spaces overlap (xy: node -> (x, y)).
    """
    order = sorted(rooms_by_level, key=floor_sort_key)
    parent = {lv: lv for lv in order}

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for la, lb in linked_pairs:
        if la in parent and lb in parent:
            parent[find(la)] = find(lb)
    circ = WALK | VERTICAL
    out = []

    def best_pair(la, lb, any_type):
        best = None
        for ra, a in rooms_by_level[la].items():
            pa = geom[ra]
            if pa.area > (80 if not any_type else 40) or (not any_type and a["type"] not in circ):
                continue
            if any_type and a["type"] in BLOCKED:
                continue
            for rb, b in rooms_by_level[lb].items():
                pb = geom[rb]
                if pb.area > (80 if not any_type else 40) or (not any_type and b["type"] not in circ):
                    continue
                if any_type and b["type"] in BLOCKED:
                    continue
                inter = pa.intersection(pb).area
                need = 0.5 * min(pa.area, pb.area) if not any_type else 0.8 * max(pa.area, pb.area)
                if inter < need:
                    continue
                score = inter / max(pa.area, pb.area) + (1 if a["type"] in VERTICAL or b["type"] in VERTICAL else 0)
                if best is None or score > best[0]:
                    best = (score, ra, rb)
        return best

    for i in range(len(order) - 1):
        la = order[i]
        best = lb = None
        for cand in order[i + 1: i + 4]:        # skip over small mezzanines
            if find(la) == find(cand):
                break
            best = best_pair(la, cand, False) or best_pair(la, cand, True)
            if best is not None:
                lb = cand
                break
        if best is None:
            continue
        _, ra, rb = best
        spot = geom[ra].intersection(geom[rb]).representative_point()

        def node(rid):
            if rid in room_nodes:
                return room_nodes[rid]
            ns = walk_nodes.get(rid)
            if not ns:
                return None
            if xy is None or len(ns) == 1:
                return ns[0]
            return min(ns, key=lambda n: (math.dist(xy[n], (spot.x, spot.y)), n))   # where the spaces stack
        na, nb = node(ra), node(rb)
        if na and nb:
            out.append((na, nb, 8.0, "Stairs", la, lb, "inferred"))
            parent[find(la)] = find(lb)
    return out
