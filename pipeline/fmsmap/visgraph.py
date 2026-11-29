"""Floor graph as a pruned visibility graph: shortest routes by construction.

Every shortest walk through a floor whose walls are polygons bends only at inside
corners of the walkable area. The walkable area is the raster the rest of the stage
uses (walls grown by one cell, so about 0.2 m off each wall line), vectorised. A graph
whose nodes are its corners, the doorways and the rooms, and whose edges are the lines of sight between
them, contains the true shortest route between any two rooms. Two prunings keep it
small without losing that:

1. Tangency. A line of sight that turns at a corner is only useful if it passes the
   corner on the outside (both of the corner's neighbours on one side of the line).
2. Greedy t-spanner. Candidate edges are taken shortest first; one is added only if
   the graph built so far cannot already get between its ends within SPANNER_T times
   its length. Stretch stays within SPANNER_T of the visibility graph, and edges along
   which other nodes already lie nearly straight are left out.

Policy is built into the walkable area. Private rooms (not in PASS_THROUGH) are cut out
of the shared area and get their own small graph joined to it only through their main
door (and suite doors). Their other doors are reached from the corridor side only, so a
route can end at any door of a room but never cross it. If shared areas are joined
only through a private room, that room is opened (the drawing gives no other way).
"""
from __future__ import annotations

import heapq
import math
from collections import defaultdict

import numpy as np
import shapely
import shapely.ops
from scipy import ndimage
from scipy.spatial import cKDTree
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.polygon import orient
from shapely.ops import unary_union
from shapely.strtree import STRtree

from .common import stable_id

CORNER_TOL = 0.0      # extra simplification before taking corners (m); 0 keeps every corner
MERGE = 1.0           # corners closer than this collapse into one (m)
BEND_TOL = 0.05       # a pass-through corner is dropped if bypassing it saves under 5% (m/m)
DOOR_SPACING = 3.0    # a wide opening gets a doorway node every this many metres
DISC = 0.35           # walkable disc kept around doorways and room nodes (m)
MIN_PIECE = 1.0       # walkable pieces smaller than this (m2) without a terminal are ignored
REACH = 60.0          # longest line of sight considered (m)
SPANNER_T = 1.02      # greedy spanner factor; 1.0 keeps every non-redundant line of sight


def _mask_poly(mask, G):
    """Walkable polygon of a raster mask: one box per run of free cells in each row,
    merged, pulled 5 cm in and smoothed. Cells keep the walls' raster margin, so the
    result stays clear of every wall."""
    rows, x0s, x1s = [], [], []
    for r in np.nonzero(mask.any(axis=1))[0]:
        line = np.concatenate([[False], mask[r], [False]])
        d = np.diff(line.astype(np.int8))
        starts, ends = np.nonzero(d == 1)[0], np.nonzero(d == -1)[0]
        rows += [r] * len(starts)
        x0s += list(starts)
        x1s += list(ends)
    if not rows:
        return Polygon()
    rows, x0s, x1s = np.array(rows), np.array(x0s), np.array(x1s)
    boxes = shapely.box(G.x0 + x0s * G.res, G.y0 + rows * G.res, G.x0 + x1s * G.res, G.y0 + (rows + 1) * G.res)
    area = shapely.union_all(boxes)
    return area.buffer(-0.05, join_style="mitre").simplify(0.12, preserve_topology=True).buffer(0)


def _cross(o, a, b):
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _corners(area):
    """Inside (reflex) corners of a walkable area that matter: taken from the outline
    simplified at CORNER_TOL (notches smaller than that bend a route by centimetres),
    then snapped back inside the exact area. Returns (point, prev, next) per corner."""
    out = []
    inner = area.buffer(-0.02)
    shapely.prepare(area)
    for g in getattr(area, "geoms", [area]):
        if g.geom_type != "Polygon" or g.is_empty:
            continue
        c = g.simplify(CORNER_TOL, preserve_topology=True)
        if c.is_empty or c.geom_type != "Polygon":
            continue
        c = orient(c, 1.0)                           # exterior CCW, holes CW: free space on the left
        for ring in [c.exterior] + list(c.interiors):
            pts = list(ring.coords)[:-1]
            n = len(pts)
            for k in range(n):
                a, p, b = pts[k - 1], pts[k], pts[(k + 1) % n]
                if _cross(a, p, b) < -1e-9:           # right turn while walking the boundary
                    q = Point(p)
                    if not area.covers(q):
                        if inner.is_empty:
                            continue
                        q = shapely.ops.nearest_points(inner, q)[0]
                        if q.distance(Point(p)) > CORNER_TOL + 0.1:
                            continue
                    out.append(((q.x, q.y), a, b))
    return out


def _tangent(p, a, b, q):
    """Line p->q passes corner p (neighbours a, b) on the outside."""
    s1, s2 = _cross(p, q, a), _cross(p, q, b)
    return s1 * s2 >= -1e-9


def _spanner(n_nodes, xy, cands, t):
    """Greedy t-spanner over candidate edges (i, j, length), shortest first."""
    adj = defaultdict(dict)
    kept = []
    for L, i, j in sorted(cands):
        limit = t * L
        dist = {i: 0.0}
        q = [(0.0, i)]
        found = False
        while q:
            d, u = heapq.heappop(q)
            if d > dist.get(u, math.inf):
                continue
            if u == j:
                found = True
                break
            for v, w in adj[u].items():
                nd = d + w
                if nd <= limit + 1e-9 and nd < dist.get(v, math.inf):
                    dist[v] = nd
                    heapq.heappush(q, (nd, v))
        if not found:
            adj[i][j] = L
            adj[j][i] = L
            kept.append((i, j, L))
    return kept


def _visible(mask, G, P0, P1):
    """Coarse check (9 samples) first, full check only for lines that pass it."""
    out = np.zeros(len(P0), bool)
    if not len(P0):
        return out
    coarse = _sample(mask, G, P0, P1, fixed=9)
    k = np.nonzero(coarse)[0]
    if len(k):
        out[k] = _sample(mask, G, P0[k], P1[k])
    return out


def _sample(mask, G, P0, P1, fixed=None):
    """Lines of sight on the walkable raster: every sample, half a cell apart, must fall
    on a walkable cell. The raster keeps the walls' margin, so a visible line stays clear
    of every wall (the stage's final vector check confirms it)."""
    out = np.zeros(len(P0), bool)
    if not len(P0):
        return out
    L = np.linalg.norm(P1 - P0, axis=1)
    order = np.argsort(L)
    H, W = mask.shape
    step = G.res * 0.5
    k = 0
    while k < len(order):
        S = fixed or int(np.ceil(L[order[min(k + 4095, len(order) - 1)]] / step)) + 2
        m = max(1, min(4096, 4_000_000 // S))
        idx = order[k:k + m]
        t = np.linspace(0.0, 1.0, S)
        pts = P0[idx, None, :] + t[None, :, None] * (P1[idx] - P0[idx])[:, None, :]
        c = np.floor((pts[..., 0] - G.x0) / G.res).astype(np.int64)
        r = np.floor((pts[..., 1] - G.y0) / G.res).astype(np.int64)
        inside = (r >= 0) & (r < H) & (c >= 0) & (c < W)
        ok = np.zeros(r.shape, bool)
        ok[inside] = mask[r[inside], c[inside]]
        out[idx] = ok.all(axis=1)
        k += m
    return out


def _graph(area, mask, G, terminals, t, stats, key, walls_prep=None):
    """Pruned visibility graph of one walkable area (polygon for its corners, raster
    mask for sight lines). Returns (points, edges[(i, j, L)], n_terminals); points[:nT]
    are the terminals."""
    nT = len(terminals)
    if area is None or area.is_empty:
        return [tuple(p) for p in terminals], [], nT
    tp = [Point(p) for p in terminals]
    area = unary_union([g for g in getattr(area, "geoms", [area])
                        if g.area >= MIN_PIECE or any(g.distance(p) < 0.05 for p in tp)])
    corners = _corners(area) if not area.is_empty else []
    # a corner lies on the outline, often just off a walkable cell: nudge it onto one
    H, W = mask.shape
    fixed = []
    for p, a, b in corners:
        for dx, dy in [(0, 0)] + [(0.1 * math.cos(t), 0.1 * math.sin(t)) for t in np.arange(8) * math.pi / 4] + \
                      [(0.2 * math.cos(t), 0.2 * math.sin(t)) for t in np.arange(8) * math.pi / 4]:
            q = (p[0] + dx, p[1] + dy)
            r, c = int((q[1] - G.y0) // G.res), int((q[0] - G.x0) // G.res)
            if 0 <= r < H and 0 <= c < W and mask[r, c]:
                fixed.append((q, a, b))
                break
    corners = fixed
    pts = [tuple(p) for p in terminals] + [c[0] for c in corners]
    if len(pts) < 2:
        return pts, [], nT
    P = np.array(pts, dtype=float)
    A = np.full((len(pts), 2), np.nan)
    B = np.full((len(pts), 2), np.nan)
    for k, c in enumerate(corners):
        A[nT + k], B[nT + k] = c[1], c[2]
    pairs = cKDTree(P).query_pairs(REACH, output_type="ndarray")
    if not len(pairs):
        return pts, [], nT
    pairs = pairs[np.lexsort((pairs[:, 1], pairs[:, 0]))]
    i, j = pairs[:, 0], pairs[:, 1]

    def tangent(u, v):
        """Line u->v passes corner u on the outside (True for terminals)."""
        d = P[v] - P[u]
        s1 = d[:, 0] * (A[u, 1] - P[u, 1]) - d[:, 1] * (A[u, 0] - P[u, 0])
        s2 = d[:, 0] * (B[u, 1] - P[u, 1]) - d[:, 1] * (B[u, 0] - P[u, 0])
        return np.isnan(A[u, 0]) | (s1 * s2 >= -1e-9)

    keep = tangent(i, j) & tangent(j, i)
    i, j = i[keep], j[keep]
    dil = ndimage.binary_dilation(mask, structure=np.ones((3, 3)))
    zone = area.buffer(1e-6)
    shapely.prepare(zone)

    def sight(Q0, Q1):
        """Strict raster sight lines are accepted; lines visible only on a one-cell looser
        raster get the exact polygon test; every accepted line is checked against walls."""
        lo = _visible(dil, G, Q0, Q1)
        vis = np.zeros(len(Q0), bool)
        kk = np.nonzero(lo)[0]
        if len(kk):
            vis[kk] = _sample(mask, G, Q0[kk], Q1[kk])
        k = np.nonzero(lo & ~vis)[0]
        if len(k):
            vis[k] = shapely.covers(zone, shapely.linestrings(np.stack([Q0[k], Q1[k]], axis=1)))
        k = np.nonzero(vis)[0]
        if len(k) and walls_prep is not None:
            vis[k] = ~shapely.intersects(walls_prep, shapely.linestrings(np.stack([Q0[k], Q1[k]], axis=1)))
        return vis

    vis = sight(P[i], P[j])
    i, j = i[vis], j[vis]
    L = np.linalg.norm(P[i] - P[j], axis=1)
    cands = [(float(L[k]), int(i[k]), int(j[k])) for k in range(len(L)) if L[k] > 1e-6]
    stats[key + "_sightlines"] += len(cands)
    cands = _on_shortest_paths(len(pts), nT, cands)
    stats[key + "_on_shortest_paths"] += len(cands)
    kept = _spanner(len(pts), pts, cands, t)
    kept = _merge_corners(P, nT, kept, sight, stats, key)
    return pts, kept, nT


def _merge_corners(P, nT, kept, sight, stats, key):
    """Corners closer than MERGE collapse into one (the busier), and pass-through corners
    whose neighbours see each other are dropped, when every resulting edge is a clear line
    of sight. A route changes by at most about 2 * MERGE per merged corner."""
    adj = defaultdict(dict)
    for i, j, L in kept:
        adj[i][j] = L
        adj[j][i] = L
    used = sorted(adj)
    if not used:
        return kept
    U = np.array(used)
    pairs = cKDTree(P[U]).query_pairs(MERGE, output_type="ndarray")
    pairs = sorted(((float(np.linalg.norm(P[U[a]] - P[U[b]])), int(U[a]), int(U[b])) for a, b in pairs))
    gone = set()
    for _d, a, b in pairs:
        if a in gone or b in gone or (a < nT and b < nT):
            continue
        keep_, drop_ = (a, b) if (a < nT or (b >= nT and len(adj[a]) >= len(adj[b]))) else (b, a)
        if drop_ < nT:
            continue
        others = [w for w in adj[drop_] if w != keep_ and w not in adj[keep_]]
        if others:
            ok = sight(np.repeat(P[[keep_]], len(others), axis=0), P[others])
            if not ok.all():
                continue
        for w in list(adj[drop_]):
            del adj[w][drop_]
            if w != keep_ and w not in adj[keep_]:
                L = float(np.linalg.norm(P[keep_] - P[w]))
                adj[keep_][w] = L
                adj[w][keep_] = L
        del adj[drop_]
        gone.add(drop_)
        stats[key + "_corners_merged"] += 1
    # pass-through corners on a nearly straight line of sight
    changed = True
    while changed:
        changed = False
        for c in sorted(adj):
            if c < nT or c in gone or len(adj[c]) != 2:
                continue
            a, b = sorted(adj[c])
            if b in adj[a]:
                continue
            Lab = float(np.linalg.norm(P[a] - P[b]))
            if adj[c][a] + adj[c][b] > Lab * (1 + BEND_TOL) or not sight(P[[a]], P[[b]])[0]:
                continue
            del adj[a][c], adj[b][c], adj[c]
            adj[a][b] = Lab
            adj[b][a] = Lab
            gone.add(c)
            stats[key + "_corners_dropped"] += 1
            changed = True
    return [(i, j, L) for i in sorted(adj) for j, L in adj[i].items() if i < j]


def _on_shortest_paths(n, nT, cands):
    """Edges that lie on a shortest path between two terminals (nodes 0..nT-1). Keeping
    only these preserves every terminal-to-terminal distance and drops every corner that
    no route needs."""
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import dijkstra
    if nT < 2 or not cands:
        return cands
    L = np.array([c[0] for c in cands])
    I = np.array([c[1] for c in cands])
    J = np.array([c[2] for c in cands])
    M = csr_matrix((np.r_[L, L], (np.r_[I, J], np.r_[J, I])), shape=(n, n))
    dist, pred = dijkstra(M, directed=False, indices=np.arange(nT), return_predecessors=True)
    used = set()
    for s in range(nT):
        seen = {s}
        row = pred[s]
        for t in range(s + 1, nT):
            if not np.isfinite(dist[s, t]):
                continue
            v = t
            while v not in seen and v >= 0:
                seen.add(v)
                u = row[v]
                if u < 0:
                    break
                used.add((min(u, v), max(u, v)))
                v = u
    return [c for c in cands if (min(c[1], c[2]), max(c[1], c[2])) in used]


def build(ids, polys, types, region, walls, walls_prep, region_prep, free, owner, walk, room_paths,
          anchor, G, pass_through, nav_walk, outside_owner, old_nodes, old_edges, old_room_node):
    """Returns (nodes, edges, room_node{i: nid}, door_nodes, stats)."""
    st = defaultdict(int)
    H, W = free.shape
    private = [i for i in range(len(ids)) if types[i] not in pass_through]
    is_priv = np.zeros(len(ids) + 1, bool)
    is_priv[private] = True
    is_walk = np.zeros(len(ids) + 1, bool)
    is_walk[:-1] = [t in nav_walk for t in types]

    # ---- doorways: free cells in a wall band or where two spaces touch
    contact = np.zeros_like(free)
    for dr, dc in ((0, 1), (1, 0)):
        a, b = owner[: H - dr, : W - dc], owner[dr:, dc:]
        m = free[: H - dr, : W - dc] & free[dr:, dc:] & (a >= 0) & (b >= 0) & (a != b)
        contact[: H - dr, : W - dc] |= m
        contact[dr:, dc:] |= m
    mask = (free & (owner < 0) & ~walk) | contact
    lab, n = ndimage.label(mask, structure=np.ones((3, 3)))
    walkish = walk | (free & (owner >= 0) & is_walk[owner])
    doors = {}            # label -> dict(xy, rooms, walk)
    objs = ndimage.find_objects(lab)
    for k in range(1, n + 1):
        sl = objs[k - 1]
        r0, r1 = max(sl[0].start - 1, 0), min(sl[0].stop + 1, H)
        c0, c1 = max(sl[1].start - 1, 0), min(sl[1].stop + 1, W)
        sub = lab[r0:r1, c0:c1] == k
        cells = np.argwhere(sub)
        if len(cells) * G.res ** 2 > 60.0:          # a whole region, not an opening
            continue
        dil = ndimage.binary_dilation(sub, structure=np.ones((3, 3)))
        ow = owner[r0:r1, c0:c1][dil & free[r0:r1, c0:c1]]
        rooms_here = sorted({int(o) for o in ow if o >= 0 and not is_walk[o]})
        touches_walk = bool((walkish[r0:r1, c0:c1] & dil).any())
        if len(rooms_here) + touches_walk < 2:
            continue
        # one doorway node per DOOR_SPACING along the opening (wide openings get several)
        c0f = cells - cells.mean(axis=0)
        axis = np.linalg.svd(c0f, full_matrices=False)[2][0] if len(cells) > 2 else np.array([1.0, 0.0])
        proj = c0f @ axis
        span = (proj.max() - proj.min()) * G.res if len(cells) > 1 else 0.0
        npts = max(1, int(round(span / DOOR_SPACING)))
        xys = []
        for j in range(npts):
            qv = proj.min() + (j + 0.5) / npts * (proj.max() - proj.min())
            c = cells[int(np.argmin(np.abs(proj - qv) + 0.01 * np.abs(c0f @ np.array([-axis[1], axis[0]]))))]
            xys.append(G.xy(int(c[0] + r0), int(c[1] + c0)))
        doors[k] = {"xys": xys, "rooms": rooms_here, "walk": touches_walk}
    # main door of each room: the first doorway on its main path; suite doors: doorways
    # between two rooms that some room's main path uses
    main_door, on_paths = {}, set()
    for i, path in room_paths.items():
        labs = [int(lab[p]) for p in path if lab[p] and int(lab[p]) in doors]
        if labs:
            main_door[i] = labs[0]
            on_paths.update(labs)
    st["doorways"] = len(doors)

    # ---- walkable areas, from the raster (connected wherever people can walk)
    priv_cells = np.isin(owner, private) & free if private else np.zeros_like(free)
    opened = set()        # private rooms opened because shared areas meet only through them

    # which graph each doorway joins: the shared area if it opens onto circulation or a
    # pass-through space; a private room's graph if it is that room's main or suite door
    pub_doors, room_doors = [], defaultdict(list)
    for k, d in doors.items():
        if d["walk"] or any(not is_priv[i] for i in d["rooms"]):
            pub_doors.append(k)
        for i in d["rooms"]:
            if is_priv[i] and (main_door.get(i) == k or (k in on_paths and not d["walk"])):
                room_doors[i].append(k)

    def public_area():
        cut = np.isin(owner, [i for i in private if i not in opened]) & free if private else np.zeros_like(free)
        m = free & ~cut
        ks = pub_doors + [k for i in opened for k in doors if i in doors[k]["rooms"]]
        ks = sorted(set(ks))
        if ks:
            m |= np.isin(lab, ks)
        return _with_discs(m, [p for k in ks for p in doors[k]["xys"]]), ks

    dist = ndimage.distance_transform_edt(free)
    space_cell = {}
    for i in range(len(ids)):
        if is_walk[i]:
            m = (owner == i) & free
            if m.any():
                space_cell[i] = np.unravel_index(int(np.argmax(np.where(m, dist, -1))), m.shape)

    near = region.difference(walls.buffer(0.05))      # 11 cm or more from every wall line

    def _with_discs(m, pts):
        """Walkable polygon and raster of mask m. A doorway is often a strip one or two
        cells wide that vectorising can cut off; a small disc around each doorway (and
        room node), kept clear of walls, keeps it joined."""
        area = _mask_poly(m, G)
        if not pts:
            return area, m
        d = unary_union([Point(p).buffer(DISC) for p in pts]).intersection(near)
        return area.union(d).buffer(0), m | G.mask(d)

    # ---- nodes and edges
    nodes, edges = {}, defaultdict(dict)
    door_node, room_node = {}, {}
    space_ids = set()

    def door_rid(k):
        d = doors[k]
        pr = [i for i in d["rooms"] if is_priv[i]]
        if pr:
            return ids[pr[0]]
        if d["rooms"]:
            return ids[d["rooms"][0]]
        return ids[outside_owner(Point(d["xys"][0]), polys, types, ids)]

    def add_node(rid, xy, tag):
        nid = stable_id("node", rid, tag, f"{xy[0]:.2f},{xy[1]:.2f}")
        nodes[nid] = (rid, float(xy[0]), float(xy[1]))
        return nid

    def dnode(k):
        """Doorway nodes of opening k (one per point along it)."""
        if k not in door_node:
            door_node[k] = [add_node(door_rid(k), p, "door") for p in doors[k]["xys"]]
        return door_node[k]

    tree = STRtree(polys)

    def rid_of(xy):
        p = Point(xy)
        for k in tree.query(p, predicate="within"):
            return ids[int(k)]
        return ids[outside_owner(p, polys, types, ids)]

    def wire(pts, kept, nT, term_ids):
        made = {}
        for k in range(len(pts)):
            if k < nT:
                made[k] = term_ids[k]
        for i, j, L in kept:
            for k in (i, j):
                if k not in made:
                    made[k] = add_node(rid_of(pts[k]), pts[k], "corner")
                    st["corner_nodes"] += 1
            a, b = made[i], made[j]
            edges[a][b] = (L, None)
            edges[b][a] = (L, None)

    def room_anchor_xy(i):
        r, c = anchor[i]
        return G.xy(r, c)

    # private rooms: anchor + main/suite doors inside the room's own area
    for i in private:
        if i not in anchor:
            continue
        rid = ids[i]
        rn = old_room_node.get(i) or add_node(rid, room_anchor_xy(i), "room")
        nodes[rn] = (rid,) + tuple(map(float, room_anchor_xy(i)))
        room_node[i] = rn
        ks = sorted(set(room_doors.get(i, [])))
        m = free & (owner == i)
        if ks:
            m |= np.isin(lab, ks)
        A, AM = _with_discs(m, [p for k in ks for p in doors[k]["xys"]] + [room_anchor_xy(i)])
        terms = [room_anchor_xy(i)] + [p for k in ks for p in doors[k]["xys"]]
        tids = [rn] + [n for k in ks for n in dnode(k)]
        pts, kept, nT = _graph(A, AM, G, terms, SPANNER_T, st, "room", walls_prep)
        wire(pts, kept, nT, tids)

    # shared area: doorways onto it, pass-through rooms' anchors, one point per
    # circulation space; repeated if a private room has to be opened to join it
    for _round in range(4):
        (A, AM), ks = public_area()
        terms, tids = [], []
        for k in ks:
            terms += doors[k]["xys"]
            tids += dnode(k)
        for i in range(len(ids)):
            if is_priv[i] and i not in opened:
                continue
            if i in anchor:
                xy = room_anchor_xy(i)
                if i not in room_node:
                    room_node[i] = old_room_node.get(i) or add_node(ids[i], xy, "room")
                    nodes[room_node[i]] = (ids[i], float(xy[0]), float(xy[1]))
                terms.append(xy)
                tids.append(room_node[i])
            elif types[i] in nav_walk and i in space_cell:
                xy = G.xy(*space_cell[i])
                terms.append(xy)
                tids.append(add_node(ids[i], xy, "space"))
                space_ids.add(tids[-1])
        snapshot = (dict(nodes), {a: dict(b) for a, b in edges.items()})
        pts, kept, nT = _graph(A, AM, G, terms, SPANNER_T, st, "shared", walls_prep)
        wire(pts, kept, nT, tids)
        shared_ids = set(tids)
        # shared pieces joined only through a private room: open that room and redo
        comp = _components(edges)
        need = []
        for i in private:
            if i in opened:
                continue
            cs = {comp.get(door_node[k][0]) for k in doors
                  if k in door_node and i in doors[k]["rooms"] and doors[k]["walk"]}
            cs.discard(None)
            if len(cs) >= 2:
                need.append(i)
        if not need:
            break
        opened.update(need)
        st["rooms_opened"] += len(need)
        nodes, edges = snapshot[0], defaultdict(dict, snapshot[1])

    # every doorway node exists even if no sight line reached it
    for k in doors:
        if k in door_node:
            continue
        if doors[k]["walk"] or any(is_priv[i] for i in doors[k]["rooms"]):
            pass
    # rooms whose own area could not reach a shared area (narrow closets, doors the raster
    # vectorisation closed): join along the traced raster path of the earlier stage
    comp = _components(edges)
    public_comps = {comp[n] for n in shared_ids if n in comp}
    for i, path in room_paths.items():
        rn = room_node.get(i)
        if rn is not None and comp.get(rn) in public_comps:
            continue
        main = None
        cand_comps = public_comps
        old = old_room_node.get(i)
        if old is None or old not in old_nodes:
            continue
        # walk the old raw chain from the room until it meets a node visible from the
        # new graph, then join there with a wall-clear segment
        seq, prev, cur = [], None, old
        seen = set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            seq.append(cur)
            nxt = [m for m in old_edges.get(cur, {}) if m != prev and m not in seen]
            prev, cur = cur, (nxt[0] if nxt else None)
            if len(seq) > 200:
                break
        if len(seq) < 2:
            continue
        for a in seq:
            if a not in nodes:
                nodes[a] = old_nodes[a]
        for a, b in zip(seq, seq[1:]):
            L = math.dist(old_nodes[a][1:], old_nodes[b][1:])
            edges[a][b] = (L, None)
            edges[b][a] = (L, None)
        room_node[i] = old
        end = np.array(old_nodes[seq[-1]][1:])
        cand = sorted((math.dist(end, v[1:]), m) for m, v in nodes.items()
                      if comp.get(m) in cand_comps and m not in seen)
        for d, m in cand[:20]:
            if _clear_seg(old_nodes[seq[-1]][1:], nodes[m][1:], walls_prep, region_prep):
                edges[seq[-1]][m] = (d, None)
                edges[m][seq[-1]] = (d, None)
                st["fallback_joins"] += 1
                break
        st["fallback_rooms"] += 1
    _repair_with_old(nodes, edges, old_nodes, old_edges, walls_prep, region_prep, st)
    for k, nid in door_node.items():
        st["door_nodes"] += 1
    door_ids = {n for v in door_node.values() for n in v}
    keep_ids = set(room_node.values()) | door_ids | space_ids
    _keep_room_routes(nodes, edges, keep_ids, st, set(room_node.values()))
    door_ids &= set(nodes)
    return nodes, edges, room_node, door_ids, st


def _keep_room_routes(nodes, edges, terminals, st, keep_always=frozenset()):
    """Keep only edges on a shortest route between two spaces, where (as in the app) a
    route may start at any node of one space and end at any node of the other. Every
    space-to-space shortest distance is preserved exactly; nothing else is kept."""
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import dijkstra
    names = sorted(nodes)
    ix = {n: k for k, n in enumerate(names)}
    I, J, W = [], [], []
    for a, nb in edges.items():
        for b, (w, _) in nb.items():
            if a in ix and b in ix:
                I.append(ix[a]); J.append(ix[b]); W.append(max(w, 1e-9))
    if not I:
        return
    M = csr_matrix((W, (I, J)), shape=(len(names), len(names)))
    groups = defaultdict(list)
    for n in sorted(terminals):           # sorted: ties between equal routes break the same way
        if n in ix:
            groups[nodes[n][0]].append(ix[n])
    keys = sorted(groups)
    used = set()
    for a in keys:
        dist, pred, _src = dijkstra(M, directed=False, indices=groups[a], return_predecessors=True, min_only=True)
        for b in keys:
            if b == a:
                continue
            tb = groups[b]
            t = tb[int(np.argmin(dist[tb]))]
            if not np.isfinite(dist[t]):
                continue
            v = t
            while pred[v] >= 0:
                u = pred[v]
                used.add((min(u, v), max(u, v)))
                v = u
    # every room node keeps its own shortest way out of its room: stair and elevator links
    # between floors, entrances and tools that start from a room's node attach there
    anchors = [ix[n] for n in sorted(keep_always) if n in ix]
    if anchors:
        group_of = {}
        for gk, members in groups.items():
            for m in members:
                group_of[m] = gk
        dist, pred = dijkstra(M, directed=False, indices=anchors, return_predecessors=True)
        for r, a in enumerate(anchors):
            own = group_of.get(a)
            order = np.argsort(dist[r])
            for t in order:
                if not np.isfinite(dist[r, t]):
                    break
                if t != a and group_of.get(int(t)) not in (own, None):
                    v = int(t)
                    while pred[r, v] >= 0:
                        u = int(pred[r, v])
                        used.add((min(u, v), max(u, v)))
                        v = u
                    break
    before = sum(len(v) for v in edges.values()) // 2
    for a in list(edges):
        for b in list(edges[a]):
            if a in ix and b in ix and (min(ix[a], ix[b]), max(ix[a], ix[b])) not in used:
                del edges[a][b]
    # nodes left without an edge go (a doorway no shortest route uses, an unused corner);
    # room nodes stay so every room keeps a node
    for n in sorted(nodes):
        if not edges.get(n) and n not in keep_always:
            nodes.pop(n)
            edges.pop(n, None)
    st["edges_off_room_routes"] += before - sum(len(v) for v in edges.values()) // 2


def _repair_with_old(nodes, edges, old_nodes, old_edges, walls_prep, region_prep, st, link_m=2.5):
    """Pieces of the floor graph that the traced (centreline-stage) graph connects but this
    graph does not (joins through rooms, unlisted gaps) are joined along the traced graph's
    own path, which is wall-checked. The largest piece absorbs the others one by one."""
    if not old_nodes:
        return
    comp = _components(edges)
    for k, n in enumerate(sorted(n for n in nodes if n not in comp)):
        comp[n] = -(k + 1)                          # lone node: its own piece
    sizes = defaultdict(int)
    for v in comp.values():
        sizes[v] += 1
    if len(sizes) < 2:
        return
    new_names = sorted(nodes)
    NP = np.array([nodes[n][1:] for n in new_names])
    tree = cKDTree(NP)
    old_names = sorted(old_nodes)
    # for each traced node: the nearest new nodes it can be linked to without touching a wall
    link = {}
    for o in old_names:
        p = old_nodes[o][1:]
        for d, k in zip(*tree.query(p, k=4, distance_upper_bound=link_m)):
            if not np.isfinite(d):
                break
            m = new_names[int(k)]
            if _clear_seg(p, nodes[m][1:], walls_prep, region_prep):
                link[o] = (m, float(d))
                break
    main = max(sizes, key=lambda c: (sizes[c], -c))
    for c in sorted(sizes, key=lambda c: (-sizes[c], c)):
        if c == main:
            continue
        starts = [o for o in old_names if o in link and comp.get(link[o][0]) == c]
        if not starts:
            continue
        # shortest traced path from this piece to any traced node linked to the main piece
        dist = {o: 0.0 for o in starts}
        prev = {}
        q = [(0.0, o) for o in starts]
        heapq.heapify(q)
        end = None
        while q:
            d, u = heapq.heappop(q)
            if d > dist[u]:
                continue
            if u in link and comp.get(link[u][0]) == main:
                end = u
                break
            for v, (w, _) in old_edges.get(u, {}).items():
                if d + w < dist.get(v, math.inf):
                    dist[v] = d + w
                    prev[v] = u
                    heapq.heappush(q, (d + w, v))
        if end is None:
            continue
        path = [end]
        while path[-1] in prev:
            path.append(prev[path[-1]])
        path = path[::-1]
        for o in path:
            if o not in nodes:
                nodes[o] = old_nodes[o]
        for a, b in zip(path, path[1:]):
            w = math.dist(old_nodes[a][1:], old_nodes[b][1:])
            edges[a][b] = (w, None)
            edges[b][a] = (w, None)
        for o in (path[0], path[-1]):
            m, d = link[o]
            if m != o:
                edges[o][m] = (d, None)
                edges[m][o] = (d, None)
        for n, cc in list(comp.items()):
            if cc == c:
                comp[n] = main
        for o in path:
            comp[o] = main
        st["pieces_joined_by_traced_path"] += 1


def _clear_seg(a, b, walls_prep, region_prep):
    s = LineString([a, b])
    return not walls_prep.intersects(s) and region_prep.covers(s)


def _components(edges):
    comp, c = {}, 0
    for s in sorted(edges):
        if s in comp:
            continue
        c += 1
        comp[s] = c
        st = [s]
        while st:
            u = st.pop()
            for v in edges.get(u, {}):
                if v not in comp:
                    comp[v] = c
                    st.append(v)
    return comp
