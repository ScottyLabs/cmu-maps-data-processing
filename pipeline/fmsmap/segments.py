"""Corridor segments: the shared pieces of the corridor network, with width and names.

Like a road in a road map, each corridor piece between two junctions is one segment:
every route along it uses the same edges. A segment carries what drawing and directions
need: its axis, its width (from the walkable raster), a footprint polygon (the axis
widened to that width and clipped to the walkable area), and a name built from the
room numbers along it. Junctions get a node, a small footprint and a name too.

Segment kinds: "corridor" (between junctions), "door" (a doorway stub from a corridor to
a doorway, and from the doorway into the room), "vertical" (stairs and elevators between
floors; added by the export, which knows both floors).
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np
from scipy import ndimage
from shapely.geometry import LineString, Point
from shapely.ops import unary_union

from .common import stable_id

WALL_MARGIN = 0.21    # the walkable raster keeps this far from wall lines (m)
MIN_WIDTH, MAX_WIDTH = 0.9, 12.0
OPEN_WIDTH = 4.0      # an unlisted space this wide reads as an open area, narrower as a hallway (m)


def _name_range(names):
    names = sorted({n for n in names if n})
    if not names:
        return None
    return names[0] if len(names) == 1 else f"{names[0]}–{names[-1]}"


def build(nodes, edges, room_nodes, door_nodes, rooms, ids, polys, types, free, G, walkable):
    """Segments of one floor in the floor's local metres (export converts to lat/lon)."""
    dist = ndimage.distance_transform_edt(free) * G.res
    H, W = free.shape

    def half_width(x, y):
        r, c = G.cell(x, y)
        if 0 <= r < H and 0 <= c < W and free[r, c]:
            return float(dist[r, c]) + WALL_MARGIN
        return None

    special = set(room_nodes) | set(door_nodes)
    net = [n for n in nodes if n not in special]
    netset = set(net)
    ndeg = {n: sum(1 for m in edges.get(n, {}) if m in netset) for n in net}
    breaks = {n for n in net if ndeg[n] != 2}

    # rooms whose doorways attach to a network node (for names)
    door_room = {}
    for d in sorted(door_nodes):            # sorted: equal distances break the same way
        if d in nodes:
            door_room[d] = rooms.get(nodes[d][0], {}).get("name")
    attached = defaultdict(set)
    for d in sorted(door_nodes):
        for m in edges.get(d, {}):
            if m in netset and door_room.get(d):
                attached[m].add(door_room[d])

    def nearest_door_name(n):
        x, y = nodes[n][1:]
        best = None
        for d, nm in door_room.items():
            if nm:
                dd = math.dist((x, y), nodes[d][1:])
                if best is None or (dd, nm) < best:
                    best = (dd, nm)
        return best[1] if best and best[0] < 8 else None

    segs, seen = [], set()
    rooms_by_name = {r.get("name"): r.get("type") for r in rooms.values()}

    def corridor_owner(path):
        """Name of the corridor space the axis mostly runs in (FMS number), if any."""
        counts = defaultdict(float)
        for a, b in zip(path, path[1:]):
            rid = nodes[a][0]
            if rooms.get(rid, {}).get("type") in ("Corridor", "Vestibule", "Ramp", "Parking"):
                counts[rid] += math.dist(nodes[a][1:], nodes[b][1:])
        if not counts:
            return None
        rid = max(sorted(counts), key=counts.get)
        return rooms[rid].get("name") or None

    # ---- corridor segments: chains of network edges between break nodes (or loops)
    starts = sorted(breaks) + sorted(n for n in net if n not in breaks)
    for s in starts:
        for m in sorted(edges.get(s, {})):
            if m not in netset or (min(s, m), max(s, m)) in seen:
                continue
            path, prev, cur = [s], s, m
            while True:
                seen.add((min(prev, cur), max(prev, cur)))
                path.append(cur)
                if cur in breaks or cur == s:
                    break
                nxt = [k for k in sorted(edges[cur]) if k in netset and k != prev]
                if not nxt:
                    break
                prev, cur = cur, nxt[0]
            pts = [nodes[n][1:] for n in path]
            axis = LineString(pts)
            if axis.length < 1e-6:
                continue
            hws = [h for h in (half_width(*axis.interpolate(t, normalized=True).coords[0])
                               for t in np.linspace(0, 1, max(3, int(axis.length / 1.0)))) if h]
            width = float(np.clip(2 * np.median(hws), MIN_WIDTH, MAX_WIDTH)) if hws else MIN_WIDTH
            foot = axis.buffer(width / 2, cap_style="flat", join_style="mitre").intersection(walkable)
            along = sorted({nm for nm in set().union(*(attached[n] for n in path)) if nm})
            mid = axis.interpolate(0.5, normalized=True)
            owner = corridor_owner(path)
            inside = any(polys[k].covers(mid) for k in range(len(polys))
                         if types[k] in ("Corridor", "Vestibule", "Ramp", "Parking"))
            space = ((f"corridor {owner}" if owner else "corridor") if inside
                     else ("the open area" if width >= OPEN_WIDTH else "the hallway"))
            if inside and owner and rooms_by_name.get(owner) == "Parking":
                space = f"parking {owner}"
            rng = _name_range(along)
            segs.append({"id": stable_id("segment", *path[:1], *path[-1:], f"{axis.length:.2f}"),
                         "kind": "corridor", "nodes": path, "length": round(axis.length, 2),
                         "width": round(width, 2), "axis": pts, "footprint": foot,
                         "name": space + (f" past {rng}" if rng else ""), "space": space,
                         "past": [along[0], along[-1]] if along else []})

    # ---- junctions
    juncs = []
    for n in sorted(breaks):
        if ndeg[n] < 3:
            continue
        x, y = nodes[n][1:]
        hw = half_width(x, y) or MIN_WIDTH / 2
        near = nearest_door_name(n)
        juncs.append({"id": stable_id("junction", n), "kind": "junction", "nodes": [n],
                      "length": 0.0, "width": round(2 * hw, 2), "axis": [(x, y)],
                      "footprint": Point(x, y).buffer(hw).intersection(walkable),
                      "name": f"junction by {near}" if near else "junction"})

    # ---- doorway stubs: from the network (or another doorway) to a doorway, and into its room
    for d in sorted(door_nodes):
        if d not in nodes:
            continue
        for m in sorted(edges.get(d, {})):
            key = (min(d, m), max(d, m))
            if key in seen:
                continue
            seen.add(key)
            pts = [nodes[d][1:], nodes[m][1:]]
            nm = door_room.get(d)
            segs.append({"id": stable_id("segment", *key), "kind": "door", "nodes": [m, d] if m in netset else [d, m],
                         "length": round(math.dist(*pts), 2), "width": MIN_WIDTH, "axis": pts,
                         "footprint": LineString(pts).buffer(MIN_WIDTH / 2, cap_style="flat").intersection(walkable),
                         "name": f"door to {nm}" if nm else "door"})
    for r in sorted(room_nodes):
        for m in sorted(edges.get(r, {})):
            key = (min(r, m), max(r, m))
            if key in seen:
                continue
            seen.add(key)
            pts = [nodes[m][1:], nodes[r][1:]]
            nm = rooms.get(nodes[r][0], {}).get("name")
            segs.append({"id": stable_id("segment", *key), "kind": "door", "nodes": [m, r],
                         "length": round(math.dist(*pts), 2), "width": MIN_WIDTH, "axis": pts,
                         "footprint": LineString(pts).buffer(MIN_WIDTH / 2, cap_style="flat").intersection(walkable),
                         "name": f"into {nm}" if nm else "into room"})
    # any network edge left (short links between junctions) is its own corridor piece
    for a in sorted(edges):
        for b in sorted(edges[a]):
            key = (min(a, b), max(a, b))
            if a < b and key not in seen:
                seen.add(key)
                pts = [nodes[a][1:], nodes[b][1:]]
                segs.append({"id": stable_id("segment", *key), "kind": "corridor", "nodes": [a, b],
                             "length": round(math.dist(*pts), 2), "width": MIN_WIDTH, "axis": pts,
                             "footprint": LineString(pts).buffer(MIN_WIDTH / 2, cap_style="flat").intersection(walkable),
                             "name": "corridor"})
    return segs + juncs
