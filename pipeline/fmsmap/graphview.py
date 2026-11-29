"""Review renders of a floor's navigation graph, drawn for people to read.

    python -m fmsmap.graphview DH:4 GHC:4 ...     -> datasets/new/review/graph/<code>-<level>.png

Corridor centrelines are thick, doorway spokes thin; nodes are marked by role (room,
doorway, junction, stair/elevator link, entrance) and plain bends are not drawn. A
sample route between the two farthest-apart rooms is overlaid with its length and
turn count. The header checks every edge against the drawn walls (the spec's rule:
ignore wall pieces under 25 px and crossings within 70 px of a door symbol).
"""
from __future__ import annotations

import heapq

import numpy as np
import json
import math
import sys
from collections import Counter, defaultdict

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection, PolyCollection
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from shapely.geometry import LineString, MultiLineString, Polygon
from shapely.ops import unary_union
from shapely.strtree import STRtree

from . import geo
from .common import BUILD, OUT, read_json

FILL = {"Corridor": "#f6e7bf", "Stairs": "#f2b8a2", "Elevator": "#e39aa0", "Restroom": "#cfe5d6",
        "Office": "#e3edf7", "Classroom": "#d4e6f2", "Laboratory": "#e4dcf0", "Operational": "#ececec",
        "Inaccessible": "#cfcfcf", "Storage": "#f0f0f0"}
DEFAULT_FILL = "#f8f4ea"
NET, SPOKE, ROUTE = "#2f5d9e", "#7aa3d6", "#1a9e55"


def _local(c):
    if isinstance(c, (list, tuple)):
        return geo.to_local(c[0], c[1])
    return geo.to_local(c["latitude"], c["longitude"])


def _floor_lines(code, level, kind):
    tf = read_json(BUILD / "floor-transforms.json")[f"{code}|{level}"]
    out = []
    for src in tf:
        f = read_json(BUILD / "joined" / src["fms_id"] / f"{level}.json")
        t = geo.Rigid.from_dict(src["transform"])
        m_per_px = 0.0254 / f["px_per_inch"]
        out += [(LineString(t.apply_array(l)), m_per_px) for l in f["lines"].get(kind, []) if len(l) >= 2]
    return out


def _outline(code, level):
    from . import shapes, voids
    tf = read_json(BUILD / "floor-transforms.json")[f"{code}|{level}"]
    parts = []
    for src in tf:
        f = read_json(BUILD / "joined" / src["fms_id"] / f"{level}.json")
        if f.get("exterior"):
            parts.append(shapes.transform_geom(voids.gross_outline(f), geo.Rigid.from_dict(src["transform"])))
    return unary_union(parts) if parts else None


def _usage(nodes, adj, kind, max_sources=80):
    """How many room-to-room shortest routes use each edge (sampled sources)."""
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import dijkstra
    names = sorted(nodes)
    ix = {n: k for k, n in enumerate(names)}
    I, J, W = [], [], []
    for a, nb in adj.items():
        for b, w in nb.items():
            I.append(ix[a]); J.append(ix[b]); W.append(max(w, 1e-6))
    if not I:
        return {}
    M = csr_matrix((W, (I, J)), shape=(len(names), len(names)))
    rooms = [ix[n] for n in names if kind[n] == "room" and adj[n]]
    src = rooms[:: max(1, len(rooms) // max_sources)][:max_sources]
    if not src:
        return {}
    dist, pred = dijkstra(M, directed=False, indices=src, return_predecessors=True)
    use = defaultdict(int)
    for r, s in enumerate(src):
        for t in rooms:
            if t == s or not np.isfinite(dist[r, t]):
                continue
            v = t
            while v != s and v >= 0:
                u = pred[r, v]
                if u < 0:
                    break
                a, b = names[u], names[v]
                use[(a, b)] += 1
                use[(b, a)] += 1
                v = u
    return use


def _dijkstra(adj, a, b):
    dist, prev, q = {a: 0.0}, {}, [(0.0, a)]
    while q:
        d, u = heapq.heappop(q)
        if u == b:
            break
        if d > dist[u]:
            continue
        for v, w in adj[u].items():
            nd = d + w
            if nd < dist.get(v, math.inf):
                dist[v], prev[v] = nd, u
                heapq.heappush(q, (nd, v))
    if b not in dist:
        return None, None
    path = [b]
    while path[-1] != a:
        path.append(prev[path[-1]])
    return path[::-1], dist[b]


def _turns(pts, min_deg=30):
    n = 0
    for p, q, r in zip(pts, pts[1:], pts[2:]):
        a1 = math.atan2(q[1] - p[1], q[0] - p[0])
        a2 = math.atan2(r[1] - q[1], r[0] - q[0])
        if abs((math.degrees(a2 - a1) + 180) % 360 - 180) >= min_deg:
            n += 1
    return n


def render(code, level, out_path, graph=None, rooms=None, kinds=None):
    graph = graph or read_json(OUT / "floorplans" / "all-graph.json")
    rooms = rooms or read_json(OUT / "floorplans" / "floorplans.json")[code][level]
    kinds = kinds or read_json(BUILD / "node-kinds.json")
    nodes = {k: v for k, v in graph.items() if v["floor"]["buildingCode"] == code and v["floor"]["level"] == level}
    xy = {k: _local(v["coordinate"]) for k, v in nodes.items()}
    edges, vertical, entrance = [], set(), set()
    adj = defaultdict(dict)
    for k, v in nodes.items():
        for n, e in v["neighbors"].items():
            if n in nodes:
                adj[k][n] = e["dist"]
                if k < n:
                    edges.append((k, n))
            elif n in graph:
                (vertical if graph[n]["floor"]["buildingCode"] == code else entrance).add(k)
    kind = {k: kinds.get(k, "bend") for k in nodes}

    # wall check (spec thresholds converted per drawing)
    walls = _floor_lines(code, level, "wall")
    doors = [l for l, _ in _floor_lines(code, level, "door")]
    m_px = walls[0][1] if walls else 0.01
    wall_geoms = [l for l, _ in walls if l.length >= 25 * m_px]
    door_zone = MultiLineString(doors).buffer(70 * m_px) if doors else None
    tree = STRtree(wall_geoms) if wall_geoms else None
    bad = []
    if tree is not None:
        for a, b in edges:
            ls = LineString([xy[a], xy[b]])
            for i in tree.query(ls):
                p = ls.intersection(wall_geoms[i])
                if not p.is_empty and not (door_zone is not None and door_zone.contains(p.representative_point())):
                    bad.append((a, b))
                    break
    attached = {nodes[k]["roomId"] for k in nodes if adj[k] or k in vertical or k in entrance}
    unattached = [r for r, rec in rooms.items() if r not in attached and rec["type"] != "Corridor"]

    # sample route, as the app routes it: from any node of room A to any node of room B
    # (A and B are the attached rooms farthest apart in the largest component)
    room_nodes = [k for k in nodes if kind[k] == "room" and adj[k]]
    comp, cid = {}, 0
    for s in sorted(nodes):
        if s in comp:
            continue
        cid += 1
        st = [s]
        comp[s] = cid
        while st:
            u = st.pop()
            for v in adj[u]:
                if v not in comp:
                    comp[v] = cid
                    st.append(v)
    big = Counter(comp[k] for k in room_nodes).most_common(1)
    route = None
    if big:
        rn = sorted(k for k in room_nodes if comp[k] == big[0][0])
        a = min(rn, key=lambda k: (xy[k][0] + xy[k][1], k))
        b = max(rn, key=lambda k: (math.dist(xy[k], xy[a]), k))
        ra, rb = nodes[a]["roomId"], nodes[b]["roomId"]
        src = [k for k in nodes if nodes[k]["roomId"] == ra]
        dst = {k for k in nodes if nodes[k]["roomId"] == rb}
        dist, prev, q = {k: 0.0 for k in src}, {}, [(0.0, k) for k in src]
        heapq.heapify(q)
        end = None
        while q:
            d, u = heapq.heappop(q)
            if d > dist[u]:
                continue
            if u in dst:
                end = u
                break
            for v, w in adj[u].items():
                if d + w < dist.get(v, math.inf):
                    dist[v], prev[v] = d + w, u
                    heapq.heappush(q, (d + w, v))
        if end is not None:
            path = [end]
            while path[-1] in prev:
                path.append(prev[path[-1]])
            route = (path[::-1], dist[end])

    # ---- draw
    fig, ax = plt.subplots(figsize=(17, 12), dpi=110)
    ol = _outline(code, level)
    if ol is not None and not ol.is_empty:
        for g in getattr(ol, "geoms", [ol]):
            if g.geom_type == "Polygon":
                ax.fill(*g.exterior.xy, facecolor="#fbfaf6", edgecolor="#9a9a9a", lw=0.8, ls="--", zorder=0)
    polys, cols = [], []
    for r in rooms.values():
        for ring in r["coordinates"]:
            polys.append([_local(c) for c in ring])
            cols.append(FILL.get(r["type"], DEFAULT_FILL))
    ax.add_collection(PolyCollection(polys, facecolors=cols, edgecolors="#b9b9b9", linewidths=0.4, zorder=1))
    if walls:
        ax.add_collection(LineCollection([list(l.coords) for l, _ in walls], colors="#555555", linewidths=0.6, zorder=2))
    if doors:
        ax.add_collection(LineCollection([list(d.coords) for d in doors], colors="#46a38f", linewidths=0.6, zorder=2))
    for rid in unattached:
        for ring in rooms[rid]["coordinates"]:
            p = [_local(c) for c in ring]
            ax.fill(*zip(*p), facecolor="none", edgecolor="#d62728", hatch="////", lw=1.0, zorder=3)
    # draw the walking network people would follow: each edge as thick as the number of
    # room-to-room shortest routes that use it; edges no route uses are left out
    use = _usage(nodes, adj, kind)
    unused = sum(1 for a, b in edges if not use.get((a, b)))
    used = [(a, b) for a, b in edges if use.get((a, b))]
    if used:
        u = np.array([use[(a, b)] for a, b in used], dtype=float)
        w = 0.6 + 3.4 * np.log1p(u) / np.log1p(u.max())
        cols = [NET if kind[a] not in ("room",) and kind[b] not in ("room",) else SPOKE for a, b in used]
        ax.add_collection(LineCollection([(xy[a], xy[b]) for a, b in used], colors=cols, linewidths=w,
                                         alpha=0.85, capstyle="round", zorder=4))
    if bad:
        ax.add_collection(LineCollection([(xy[a], xy[b]) for a, b in bad], colors="#e8202a", linewidths=2.4, zorder=6))
    if route:
        pts = [xy[k] for k in route[0]]
        ax.plot(*zip(*pts), color=ROUTE, lw=4.5, alpha=0.8, solid_capstyle="round", zorder=5)
        for p, q in zip(pts, pts[1:]):
            if math.dist(p, q) > 4:
                m = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
                ax.annotate("", xy=(m[0] + (q[0] - p[0]) * 0.02, m[1] + (q[1] - p[1]) * 0.02), xytext=m,
                            arrowprops=dict(arrowstyle="-|>", color="white", lw=0, mutation_scale=12), zorder=6)
        for k, lab in ((route[0][0], "A"), (route[0][-1], "B")):
            ax.scatter(*xy[k], s=260, c=ROUTE, edgecolors="white", linewidths=1.5, zorder=9)
            ax.text(*xy[k], lab, color="white", fontsize=9, fontweight="bold", ha="center", va="center", zorder=10)

    def mark(sel, **kw):
        pts = [xy[k] for k in sel]
        if pts:
            ax.scatter(*zip(*pts), **kw)

    mark([k for k in nodes if kind[k] == "junction"], s=14, c=NET, zorder=7)
    mark([k for k in nodes if kind[k] == "door"], s=22, marker="s", c="white", edgecolors="#222", linewidths=0.8, zorder=7)
    mark([k for k in nodes if kind[k] == "room"], s=34, c="white", edgecolors=NET, linewidths=1.3, zorder=7)
    mark(sorted(vertical), s=110, marker="^", c="#8e44ad", edgecolors="white", zorder=8)
    mark(sorted(entrance), s=150, marker="*", c="#f39c12", edgecolors="black", linewidths=0.5, zorder=8)
    for r in rooms.values():
        if r["name"] and r["type"] != "Corridor":
            x, y = _local(r["labelPosition"])
            ax.text(x, y + 0.8, r["name"], fontsize=5.5, ha="center", va="bottom", color="#444", zorder=8)

    kc = Counter(kind.values())
    lines = [f"{code} {level}   nodes {len(nodes)} (rooms {kc['room']}, doorways {kc['door']}, junctions {kc['junction']}, "
             f"bends {kc['bend']}, ends {kc['end']})   edges {len(edges)}",
             f"rooms attached {len(rooms) - sum(1 for r in rooms.values() if r['type'] == 'Corridor') - len(unattached)}"
             f"/{len(rooms) - sum(1 for r in rooms.values() if r['type'] == 'Corridor')}   "
             f"stair/elevator links {len(vertical)}   entrances {len(entrance)}   "
             f"edges drawn by use ({unused} edges no sampled route uses are hidden)",
             (f"edges crossing a drawn wall: {len(bad)}" if walls else
              "no wall layer in this drawing: walls taken from space outlines")]
    if route:
        from .navmesh import PASS_THROUGH
        p = [xy[k] for k in route[0]]
        ends = {nodes[route[0][0]]["roomId"], nodes[route[0][-1]]["roomId"]}
        through = sorted({rooms[nodes[k]["roomId"]]["name"] or "?" for k in route[0][1:-1]
                          if kind[k] == "room" and nodes[k]["roomId"] not in ends and nodes[k]["roomId"] in rooms
                          and rooms[nodes[k]["roomId"]]["type"] not in PASS_THROUGH})
        lines.append(f"sample route A -> B: {route[1]:.0f} m, {len(route[0]) - 1} edges, {_turns(p)} turns over 30 deg, "
                     + (f"passes through private rooms {', '.join(through)}" if through else "no private room crossed"))
    try:
        q = read_json(OUT / "reports" / "graph-quality.json")["per_floor"].get(f"{code}-{level}", {})
    except FileNotFoundError:
        q = {}
    if q.get("pairs"):
        lines.append(f"route stretch vs shortest walk ({q['pairs']} room pairs): median {q['median']:.2f}, "
                     f"90th percentile {q['p90']:.2f}, over 1.3x {100 * q['over_1_3']:.0f}%")
    ax.set_title("\n".join(lines), fontsize=11, loc="left", family="monospace")
    handles = [Line2D([], [], color=NET, lw=3.5, label="walking network (width = routes using it)"),
               Line2D([], [], color=SPOKE, lw=1.1, label="last leg into a room"),
               Line2D([], [], color=ROUTE, lw=4, alpha=0.8, label="sample route A -> B"),
               Line2D([], [], marker="o", ls="", mfc="white", mec=NET, ms=7, label="room node"),
               Line2D([], [], marker="s", ls="", mfc="white", mec="#222", ms=6, label="doorway node"),
               Line2D([], [], marker="o", ls="", color=NET, ms=4, label="junction"),
               Line2D([], [], marker="^", ls="", color="#8e44ad", ms=9, label="stair/elevator to other floor"),
               Line2D([], [], marker="*", ls="", color="#f39c12", mec="black", ms=11, label="entrance / bridge"),
               Line2D([], [], color="#555555", lw=1, label="wall (A-WALL)"),
               Line2D([], [], color="#46a38f", lw=1, label="door symbol (A-DOOR)"),
               Line2D([], [], color="#e8202a", lw=2.4, label="edge crossing a wall"),
               Patch(facecolor="none", edgecolor="#d62728", hatch="////", label="space with no path"),
               Patch(facecolor="#fbfaf6", edgecolor="#9a9a9a", ls="--", label="floor outline (A-SPAC-EXTR)")]
    ax.legend(handles=handles, loc="upper left", bbox_to_anchor=(1.0, 1.0), fontsize=8, frameon=False)
    ax.set_aspect("equal")
    ax.autoscale()
    ax.axis("off")
    x0, _ = ax.get_xlim()
    y0, _ = ax.get_ylim()
    ax.plot([x0 + 2, x0 + 12], [y0 + 2, y0 + 2], color="black", lw=2)
    ax.text(x0 + 7, y0 + 3, "10 m", ha="center", fontsize=8)
    fig.tight_layout()
    fig.savefig(out_path, dpi=110, bbox_inches="tight", pad_inches=0.15)   # no blank margins
    plt.close(fig)
    return {"nodes": len(nodes), "edges": len(edges), "kinds": dict(kc), "wall_crossings": len(bad) if walls else None,
            "unattached": len(unattached), "route_m": round(route[1], 1) if route else None}


def render_route(code, level, out_path, style, graph, rooms, kinds, segments, a_room=None, b_room=None):
    """One route drawn the way an app would show it, from the corridor network's segments.

    style "centre": the route along the corridor axes, numbered steps.
    style "ribbon": each corridor and junction on the route filled to its width, with a
    numbered arrow where the route turns; the step list beside the map."""
    from matplotlib.patches import FancyArrowPatch, Polygon as MplPolygon
    from . import directions
    nodes = {k: v for k, v in graph.items() if v["floor"]["buildingCode"] == code and v["floor"]["level"] == level}
    xy = {k: _local(v["coordinate"]) for k, v in nodes.items()}
    adj = defaultdict(dict)
    for k, v in nodes.items():
        for n, e in v["neighbors"].items():
            if n in nodes:
                adj[k][n] = math.dist(xy[k], xy[n])
    floor = f"{code}-{level}"
    segs = {sid: s for sid, s in segments.items() if floor in s["floors"]}
    eidx = directions.edge_index(segs)
    junction_at = {s["nodes"][0]: s["name"] for s in segs.values() if s["kind"] == "junction"}
    name_of = {k: rooms[v["roomId"]]["name"] for k, v in nodes.items() if v["roomId"] in rooms
               and kinds.get(k) in ("room", "door") and rooms[v["roomId"]]["type"] != "Corridor"}

    # route: given rooms, else the two attached rooms farthest apart (as in the review view)
    room_nodes = sorted(k for k in nodes if kinds.get(k) == "room" and adj[k])
    comp, cid = {}, 0
    for s0 in sorted(nodes):
        if s0 in comp:
            continue
        cid += 1
        stack = [s0]
        comp[s0] = cid
        while stack:
            u = stack.pop()
            for v in adj[u]:
                if v not in comp:
                    comp[v] = cid
                    stack.append(v)
    biggest = Counter(comp[k] for k in room_nodes).most_common(1)
    room_nodes = [k for k in room_nodes if biggest and comp[k] == biggest[0][0]]
    if a_room is None and not room_nodes:
        return None
    if a_room is None:
        a = min(room_nodes, key=lambda k: (xy[k][0] + xy[k][1], k))
        b = max(room_nodes, key=lambda k: (math.dist(xy[k], xy[a]), k))
        a_room, b_room = nodes[a]["roomId"], nodes[b]["roomId"]
    src = [k for k in nodes if nodes[k]["roomId"] == a_room]
    dst = {k for k in nodes if nodes[k]["roomId"] == b_room}
    dist, prev, q = {k: 0.0 for k in src}, {}, [(0.0, k) for k in src]
    heapq.heapify(q)
    end = None
    while q:
        d, u = heapq.heappop(q)
        if d > dist[u]:
            continue
        if u in dst:
            end = u
            break
        for v, w in adj[u].items():
            if d + w < dist.get(v, math.inf):
                dist[v], prev[v] = d + w, u
                heapq.heappush(q, (d + w, v))
    if end is None:
        return None
    path = [end]
    while path[-1] in prev:
        path.append(prev[path[-1]])
    path = path[::-1]
    steps = directions.steps(path, xy, segs, eidx, junction_at, name_of)

    fig, ax = plt.subplots(figsize=(17, 12), dpi=110)
    polys, cols = [], []
    for r in rooms.values():
        for ring in r["coordinates"]:
            polys.append([_local(c) for c in ring])
            cols.append("#f1efe9" if r["type"] != "Corridor" else "#fbf6e6")
    ax.add_collection(PolyCollection(polys, facecolors=cols, edgecolors="#c9c5bb", linewidths=0.4, zorder=1))
    walls = _floor_lines(code, level, "wall")
    if walls:
        ax.add_collection(LineCollection([list(l.coords) for l, _ in walls], colors="#8a8a8a", linewidths=0.5, zorder=2))
    for r in rooms.values():
        if r["name"] and r["type"] != "Corridor":
            x, y = _local(r["labelPosition"])
            ax.text(x, y, r["name"], fontsize=5.5, ha="center", va="center", color="#666", zorder=3)
    used = []
    for p, q2 in zip(path, path[1:]):
        sid = eidx.get((p, q2))
        if sid and sid not in used:
            used.append(sid)
    ROUTE_C = "#1a73e8"
    if style == "ribbon":
        # every corridor drawn faintly to its width, the route's segments filled
        for s in segs.values():
            if s["kind"] in ("corridor", "junction"):
                for ring in s["footprint"]:
                    ax.add_patch(MplPolygon([_local(c) for c in ring], closed=True, facecolor="#e6e2d6",
                                            edgecolor="none", zorder=2))
        # the ribbon: the route itself, widened to each segment's width and clipped to that
        # segment's footprint, so only the part of a corridor the route uses is filled
        from shapely.geometry import Polygon as ShPolygon
        pieces = []
        for p, q2 in zip(path, path[1:]):
            s = segs.get(eidx.get((p, q2)), {})
            w = s.get("width") or 1.0
            piece = LineString([xy[p], xy[q2]]).buffer(w / 2, join_style="round")
            fps = [ShPolygon([_local(c) for c in ring]) for ring in s.get("footprint", []) if len(ring) >= 4]
            if fps:
                clip = unary_union([f.buffer(0) for f in fps]).buffer(0.3)
                piece = piece.intersection(clip) if not piece.intersection(clip).is_empty else piece
            pieces.append(piece)
        ribbon = unary_union(pieces).buffer(0.15).buffer(-0.15)
        for g in getattr(ribbon, "geoms", [ribbon]):
            if g.geom_type == "Polygon" and not g.is_empty:
                ax.add_patch(MplPolygon(list(g.exterior.coords), closed=True, facecolor=ROUTE_C, alpha=0.35,
                                        edgecolor=ROUTE_C, lw=0.8, zorder=4))
        pts = [xy[k] for k in path]
        ax.plot(*zip(*pts), color=ROUTE_C, lw=1.2, alpha=0.9, zorder=5)
        # direction arrows every 6 m along the route taken as one line, each pointing the
        # local way of travel; positions at a real corner (over 30 degrees within 1.5 m)
        # are skipped, so arrows never pile up at bends
        line = LineString(pts)
        spacing, look = 6.0, 1.5
        t = spacing / 2
        while t < line.length - look:
            p0 = line.interpolate(max(t - look, 0)).coords[0]
            p1 = line.interpolate(t).coords[0]
            p2 = line.interpolate(min(t + look, line.length)).coords[0]
            h_in = math.atan2(p1[1] - p0[1], p1[0] - p0[0])
            h_out = math.atan2(p2[1] - p1[1], p2[0] - p1[0])
            bend = abs((math.degrees(h_out - h_in) + 180) % 360 - 180)
            if bend <= 30 and t >= look:
                d = (p2[0] - p0[0], p2[1] - p0[1])
                n = math.hypot(*d) or 1.0
                d = (d[0] / n, d[1] / n)
                ax.add_patch(FancyArrowPatch((p1[0] - d[0] * 0.6, p1[1] - d[1] * 0.6),
                                             (p1[0] + d[0] * 0.6, p1[1] + d[1] * 0.6),
                                             arrowstyle="-|>", mutation_scale=10, color="white", lw=1.4, zorder=6))
                t += spacing
            else:
                t += 0.5          # at a corner: try a little further on
    else:
        net = [(xy[a], xy[b]) for a in nodes for b in adj[a] if a < b and eidx.get((a, b)) in segs
               and segs[eidx[(a, b)]]["kind"] == "corridor"]
        ax.add_collection(LineCollection(net, colors="#9fb6d9", linewidths=1.2, zorder=3))
        pts = [xy[k] for k in path]
        ax.plot(*zip(*pts), color=ROUTE_C, lw=4, solid_capstyle="round", zorder=5)
    # numbered steps: a badge where each step starts
    num = 0
    for st in steps:
        if st["kind"] in ("start", "walk"):
            continue
        num += 1
        x, y = xy[st["node"]]
        ax.scatter([x], [y], s=230, c="#ea4335" if st["kind"] != "end" else "#188038", edgecolors="white",
                   linewidths=1.5, zorder=8)
        ax.text(x, y, str(num), color="white", fontsize=8, fontweight="bold", ha="center", va="center", zorder=9)
        st["badge"] = num
    for k, lab in ((path[0], "A"), (path[-1], "B")):
        ax.scatter(*xy[k], s=300, c="#188038", edgecolors="white", linewidths=1.5, zorder=8)
        ax.text(*xy[k], lab, color="white", fontsize=9, fontweight="bold", ha="center", va="center", zorder=9)
    total = sum(math.dist(xy[p], xy[q2]) for p, q2 in zip(path, path[1:]))
    lines = []
    for st in steps:
        prefix = f"{st['badge']}. " if "badge" in st else "   "
        lines.append(prefix + st["text"])
    ax.text(1.01, 1.0, f"{name_of.get(path[0], '?')} to {name_of.get(path[-1], '?')}: {total:.0f} m\n\n" + "\n".join(lines),
            transform=ax.transAxes, va="top", ha="left", fontsize=9, family="monospace")
    ax.set_title(f"{code} {level}   route view ({'ribbon: corridors filled to their width' if style == 'ribbon' else 'centre line, for testing'})",
                 fontsize=11, loc="left", family="monospace")
    ax.set_aspect("equal")
    ax.autoscale()
    ax.axis("off")
    x0, _ = ax.get_xlim()
    y0, _ = ax.get_ylim()
    ax.plot([x0 + 2, x0 + 12], [y0 + 2, y0 + 2], color="black", lw=2)
    ax.text(x0 + 7, y0 + 3, "10 m", ha="center", fontsize=8)
    fig.tight_layout()
    fig.savefig(out_path, dpi=110, bbox_inches="tight", pad_inches=0.15)   # no blank margins
    plt.close(fig)
    return {"from": name_of.get(path[0]), "to": name_of.get(path[-1]), "metres": round(total, 1),
            "steps": [s["text"] for s in steps], "segments_used": len(used)}


if __name__ == "__main__":
    out = OUT / "review" / "graph"
    out.mkdir(parents=True, exist_ok=True)
    g = read_json(OUT / "floorplans" / "all-graph.json")
    fp = read_json(OUT / "floorplans" / "floorplans.json")
    kinds = read_json(BUILD / "node-kinds.json")
    seg_path = OUT / "floorplans" / "segments.json"
    segments = read_json(seg_path) if seg_path.exists() else None
    for spec in sys.argv[1:]:
        code, level = spec.split(":")
        print(spec, json.dumps(render(code, level, out / f"{code}-{level}.png", g, fp[code][level], kinds)))
        if segments:
            for style in ("centre", "ribbon"):
                r = render_route(code, level, out / f"{code}-{level}-route-{style}.png", style, g, fp[code][level],
                                 kinds, segments)
                print(" ", style, json.dumps(r))
