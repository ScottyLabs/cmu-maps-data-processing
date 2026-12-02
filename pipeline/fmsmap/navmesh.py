"""Stage 5 (wall-aware): floor graph traced through walkable space.

The graph never crosses a drawn wall. It is built in four steps:

1. Walkable space. The floor's spaces are merged (gaps up to 0.9 m closed, so a
   doorway through a wall joins the two rooms) and the A-WALL lines are cut out.
   Door symbols (A-DOOR) reopen the wall where they sit. A drawing with no wall
   layer uses the space outlines as walls, opened at the portals the room-link
   rules accept (graph.room_links).
2. Corridor centrelines. The walkable part of circulation spaces is rasterised
   and thinned to a one-pixel skeleton; short spurs are pruned.
3. Room paths. A multi-source least-cost search from the skeleton reaches each
   room's most open point (farthest from walls). A step inside a room costs more
   than one in a corridor, so a path follows corridors and enters its room by the
   nearest opening; it passes through another room only for a suite. Skeleton islands that walls separate are joined the same way, or stay
   apart when no opening exists.
4. Simplification. Every pixel chain is reduced with Ramer-Douglas-Peucker,
   constrained so that a shortcut is only taken when the straight segment stays
   clear of every wall and inside the floor. A final check counts any segment
   that still touches a wall.
"""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np
import shapely
from scipy import ndimage
from shapely.geometry import LineString, Point
from shapely.ops import unary_union
from skimage.graph import MCP_Geometric
from skimage.morphology import skeletonize

from . import graph as g0
from .common import stable_id

WALL_HALF = 0.06      # half thickness given to a wall line (m)
DOOR_OPEN = 0.45      # a door symbol clears walls within this distance (m)
CLOSE = 0.45          # spaces closer than 2*CLOSE merge through the wall gap
CORRIDOR_GAP = 3.0    # with drawn walls: unlisted corridors up to 6 m wide are walkable
RDP_EPS = 0.35        # max deviation of a simplified chain from the traced one (m)
SPUR = 1.5            # skeleton dead ends shorter than this are pruned (m)
OTHER_ROOM = 4.0      # cost multiplier for crossing a room that is not the target
WALK_COST = 1.0


# ---------------------------------------------------------------- geometry
def _buf(geoms, d, cap="round"):
    """Union of each geometry buffered by d (much faster than buffering the union)."""
    if not geoms:
        return shapely.Polygon()
    return shapely.union_all(shapely.buffer(np.asarray(geoms, dtype=object), d, cap_style=cap))


def _door_hulls(door_lines):
    """A door symbol's swing arc spans the opening; its hull covers the chord across the wall."""
    return list(shapely.convex_hull(np.asarray(door_lines, dtype=object)))


def _obstacles(polys, walls, door_lines, portals, grow=0.0):
    """(walls polygon, source). Drawn walls minus door openings, else room outlines minus portals.

    grow widens the walls (and narrows the openings) by that much, for rasterising."""
    if walls:
        # grown walls get square caps so the margin also covers each wall's ends
        w = _buf([l for l in walls if l.length > 0.02], WALL_HALF + grow, "square" if grow else "flat")
        if door_lines:
            w = w.difference(_buf(_door_hulls(door_lines), max(DOOR_OPEN - grow, 0.05)))
        return w, "drawing"
    w = _buf([p.boundary for p in polys], WALL_HALF + grow, "square" if grow else "flat")
    if portals:
        w = w.difference(_buf(portals, max(0.65 - grow, 0.05)))
    return w, "outlines"


def _region(polys, door_lines, walled=False, outline=None):
    """Floor area that may be walked. With drawn walls, gaps up to 2*CORRIDOR_GAP between
    spaces are closed too: corridors the FMS inventory leaves out, bounded by the walls.
    A plausible gross outline (A-SPAC-EXTR) adds unlisted floor area such as garage decks."""
    merged = unary_union([p.buffer(0) for p in polys])
    if outline is not None:
        merged = merged.union(outline)
    close = CORRIDOR_GAP if walled else CLOSE
    region = merged.buffer(close, join_style="mitre").buffer(-close, join_style="mitre")
    if door_lines:   # doorways through walls thicker than 2*CLOSE
        region = region.union(_buf(_door_hulls(door_lines), DOOR_OPEN).intersection(merged.buffer(0.7)))
    return region.union(merged).buffer(0)


class Grid:
    def __init__(self, region, res):
        x0, y0, x1, y1 = region.bounds
        self.res, self.x0, self.y0 = res, x0 - res, y0 - res
        self.nx = int(math.ceil((x1 - x0) / res)) + 3
        self.ny = int(math.ceil((y1 - y0) / res)) + 3
        xs = self.x0 + (np.arange(self.nx) + 0.5) * res
        ys = self.y0 + (np.arange(self.ny) + 0.5) * res
        self.X, self.Y = np.meshgrid(xs, ys)

    def mask(self, geom):
        """Cells whose centre lies in geom. Only the cells inside geom's bounding box can,
        so only those are tested (the result is the same as testing the whole grid)."""
        out = np.zeros(self.X.shape, bool)
        if geom.is_empty:
            return out
        bx0, by0, bx1, by1 = geom.bounds
        c0 = max(int(math.floor((bx0 - self.x0) / self.res)) - 1, 0)
        c1 = min(int(math.ceil((bx1 - self.x0) / self.res)) + 1, self.nx)
        r0 = max(int(math.floor((by0 - self.y0) / self.res)) - 1, 0)
        r1 = min(int(math.ceil((by1 - self.y0) / self.res)) + 1, self.ny)
        if c0 >= c1 or r0 >= r1:
            return out
        shapely.prepare(geom)
        out[r0:r1, c0:c1] = shapely.contains_xy(geom, self.X[r0:r1, c0:c1], self.Y[r0:r1, c0:c1])
        return out

    def xy(self, r, c):
        return (self.x0 + (c + 0.5) * self.res, self.y0 + (r + 0.5) * self.res)

    def cell(self, x, y):
        return (int((y - self.y0) / self.res), int((x - self.x0) / self.res))


# ---------------------------------------------------------------- skeleton
_NB = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]


def _neighbours(sk, r, c):
    out = []
    for dr, dc in _NB:
        rr, cc = r + dr, c + dc
        if 0 <= rr < sk.shape[0] and 0 <= cc < sk.shape[1] and sk[rr, cc]:
            out.append((rr, cc))
    return out


def _branches(sk):
    """Split a skeleton into pixel chains between junction/end pixels."""
    pix = set(zip(*np.nonzero(sk)))
    deg = {p: len(_neighbours(sk, *p)) for p in pix}
    ends = {p for p, d in deg.items() if d != 2}
    seen_edges, chains = set(), []
    for s in sorted(ends):
        for n in _neighbours(sk, *s):
            if (s, n) in seen_edges:
                continue
            chain, prev, cur = [s], s, n
            while True:
                chain.append(cur)
                seen_edges.add((prev, cur)); seen_edges.add((cur, prev))
                if cur in ends:
                    break
                nxt = [q for q in _neighbours(sk, *cur) if q != prev and (cur, q) not in seen_edges]
                if not nxt:
                    break
                prev, cur = cur, nxt[0]
            chains.append(chain)
    # pure loops (no junction): start anywhere
    covered = {p for ch in chains for p in ch}
    for p in sorted(pix - covered):
        if p in covered:
            continue
        chain, prev, cur = [p], None, p
        while True:
            nxt = [q for q in _neighbours(sk, *cur) if q != prev and q not in chain[1:]]
            if not nxt:
                break
            prev, cur = cur, nxt[0]
            chain.append(cur)
            if cur == p:
                break
        covered.update(chain)
        chains.append(chain)
    return chains


def _prune(sk, min_px):
    """Remove dead-end branches shorter than min_px pixels (repeat until stable)."""
    sk = sk.copy()
    for _ in range(4):
        removed = False
        for ch in _branches(sk):
            a, b = ch[0], ch[-1]
            da, db = len(_neighbours(sk, *a)), len(_neighbours(sk, *b))
            if len(ch) < min_px and (da == 1) != (db == 1) and min(da, db) == 1:
                for p in ch:
                    if len(_neighbours(sk, *p)) <= 2 or p in (a, b) and (da == 1 and p == a or db == 1 and p == b):
                        sk[p] = False
                removed = True
        if not removed:
            break
    return skeletonize(sk)


# ---------------------------------------------------------------- simplification
def _clear(seg, walls_prep, region_prep):
    return not walls_prep.intersects(seg) and region_prep.covers(seg)


def rdp(points, keep, walls_prep, region_prep, eps=RDP_EPS):
    """Wall-constrained Ramer-Douglas-Peucker. Returns the kept indices (always 0 and n-1)."""
    n = len(points)
    if n <= 2:
        return list(range(n))
    out = {0, n - 1} | {i for i in keep if 0 < i < n - 1}
    anchors = sorted(out)
    pts = np.asarray(points)

    def rec(i, j):
        if j <= i + 1:
            return
        a, b = pts[i], pts[j]
        ab = b - a
        L = math.hypot(*ab)
        mid = pts[i + 1:j]
        if L < 1e-9:
            d = np.linalg.norm(mid - a, axis=1)
        else:
            d = np.abs(ab[0] * (mid[:, 1] - a[1]) - ab[1] * (mid[:, 0] - a[0])) / L
        k = int(np.argmax(d))
        if d[k] <= eps and _clear(LineString([a, b]), walls_prep, region_prep):
            return
        split = i + 1 + k if d[k] > eps else (i + j) // 2
        out.add(split)
        rec(i, split)
        rec(split, j)

    for i, j in zip(anchors, anchors[1:]):
        rec(i, j)
    return sorted(out)


# ---------------------------------------------------------------- tidy
SHORT = 0.75          # edges shorter than this are contracted (m)
FOOT_SNAP = 0.75      # a spoke's foot snaps to a corridor node this close (m)
SHORTCUT_REACH = 30.0  # doorway shortcuts across open space reach this far (m)
SHORTCUT_RATIO = 1.4  # ... when the graph path is this many times the straight line
SHORTCUT_MAX = 1      # ... at most this many per doorway
DOOR_PAIRS_MAX = 1    # ... plus this many direct links to other doorways
RUN_EPS = 1.0         # tolerance when straightening a corridor run between junctions (m)
SPOKE = 4.0           # a doorway is joined straight to a corridor within this distance (m)


def tidy(nodes, edges, protected, door_nodes, room_side, walls_prep, region_prep, make_node, G, no_go=None):
    """Remove nodes that route nothing. Every new or moved edge is checked against walls.

    1. Straight spokes: a doorway joins the nearest corridor edge at the foot of the
       perpendicular, replacing the traced tail when that tail was a plain chain.
    2. Contraction: edges under SHORT merge into the protected or busier end.
    3. Each run between junctions is straightened with RDP at RUN_EPS.
    4. Dead-end stubs with nothing at their end are pruned.
    5. Doorways get a direct edge across open space (decks, lobbies) where the graph
       path is over SHORTCUT_RATIO times the straight line, never across a private room.
    Rooms and doorways are never moved or removed."""
    st = defaultdict(int)

    def xy(n):
        return nodes[n][1:]

    def ok(a, b):
        return _clear(LineString([a, b]), walls_prep, region_prep)

    def link(a, b, kind=None):
        d = math.dist(xy(a), xy(b))
        edges[a][b] = (d, kind)
        edges[b][a] = (d, kind)

    def unlink(a, b):
        edges[a].pop(b, None)
        edges[b].pop(a, None)

    def drop(n):
        for m in list(edges.get(n, {})):
            unlink(n, m)
        edges.pop(n, None)
        nodes.pop(n, None)

    def free_node(n):
        return n not in protected

    # 1. straight spokes
    for d in sorted(door_nodes):
        rs = room_side.get(d)
        out = [m for m in edges.get(d, {}) if m != rs]
        if len(out) != 1:
            continue
        # tail: plain chain from the doorway to the network
        tail, prev, cur = [], d, out[0]
        while free_node(cur) and len(edges.get(cur, {})) == 2 and len(tail) < 50:
            tail.append(cur)
            nxt = [m for m in edges[cur] if m != prev][0]
            prev, cur = cur, nxt
        end = cur
        if not free_node(end):
            continue
        tail_set = set(tail)
        p = Point(xy(d))
        best = None
        cand = [(a, b) for a in sorted(nodes) if free_node(a) and a not in tail_set
                for b in edges.get(a, {}) if a < b and free_node(b) and b not in tail_set]
        if cand:
            # distances to every edge at once, as a filter; the choice itself is made with
            # shapely's exact distance, in the original order, among the near-ties
            A = np.array([xy(a) for a, _ in cand])
            AB = np.array([xy(b) for _, b in cand]) - A
            P = np.array(xy(d))
            L2 = (AB * AB).sum(axis=1)
            t = np.clip(((P - A) * AB).sum(axis=1) / np.where(L2 > 0, L2, 1.0), 0.0, 1.0)
            dd = np.hypot(*(A + AB * t[:, None] - P).T)
            near = dd <= SPOKE + 1e-6
            if near.any():
                lim = dd[near].min() + 1e-6
                for k in np.nonzero(near & (dd <= lim))[0]:
                    a, b = cand[k]
                    seg = LineString([xy(a), xy(b)])
                    dist = seg.distance(p)
                    if dist <= SPOKE and (best is None or dist < best[0]):
                        best = (dist, a, b, seg)
        if best is None:
            continue
        dist, a, b, seg = best
        f = seg.interpolate(seg.project(p))
        old_len = sum(math.dist(xy(u), xy(v)) for u, v in zip([d] + tail, tail + [end]))
        if dist >= old_len - 0.05 or not ok(xy(d), (f.x, f.y)):
            continue
        # target: an existing end if the foot is close to it, else a new node on (a, b)
        da, db = math.dist((f.x, f.y), xy(a)), math.dist((f.x, f.y), xy(b))
        if min(da, db) < FOOT_SNAP:
            t = a if da <= db else b
        else:
            t = None
        if t is not None and not ok(xy(d), xy(t)):
            continue
        if t is None:
            n_before = len(nodes)
            t = make_node(G.cell(f.x, f.y))
            if len(nodes) == n_before:     # that cell already holds a node: leave as traced
                continue
            nodes[t] = (nodes[a][0], f.x, f.y)
            unlink(a, b)
            link(a, t)
            link(t, b)
        for u, v in zip([d] + tail, tail + [end]):
            unlink(u, v)
        for n in tail:
            if not edges.get(n):
                drop(n)
        link(d, t)
        st["straight_spokes"] += 1

    # 2. contract short edges
    changed = True
    while changed:
        changed = False
        es = sorted((math.dist(xy(a), xy(b)), a, b) for a in nodes for b in edges.get(a, {}) if a < b)
        for L, a, b in es:
            if L >= (CORRIDOR_JUNCTION if BUILDER == "corridor" else SHORT):
                break
            if a not in nodes or b not in nodes or b not in edges.get(a, {}):
                continue
            if not free_node(a) and not free_node(b):
                continue
            if BUILDER == "corridor" and not (free_node(a) and free_node(b)):
                continue      # the corridor axis never moves onto a doorway
            keep, gone = (a, b) if (not free_node(a) or (free_node(b) and len(edges[a]) >= len(edges[b]))) else (b, a)
            if not free_node(gone):
                keep, gone = gone, keep
            others = [m for m in edges[gone] if m != keep]
            if all(ok(xy(keep), xy(m)) for m in others):
                for m in others:
                    link(keep, m)
                drop(gone)
                st["contracted"] += 1
                changed = True

    # 3. straighten runs: each chain of pass-through nodes between two junctions/ends is
    # simplified as one polyline (wall-constrained RDP, looser than the pixel pass)
    seen = set()
    for n in sorted(nodes):
        if n in seen or n not in nodes or not free_node(n) or len(edges.get(n, {})) != 2:
            continue
        # walk both ways to the chain ends
        run = [n]
        seen.add(n)
        for direction in (0, 1):
            prev, cur = n, sorted(edges[n])[direction]
            part = []
            while cur not in seen and free_node(cur) and len(edges.get(cur, {})) == 2:
                part.append(cur)
                seen.add(cur)
                nxt = [m for m in edges[cur] if m != prev]
                prev, cur = cur, nxt[0]
            part.append(cur)
            run = (part[::-1] + run) if direction == 0 else (run + part)
        if len(run) < 3 or run[0] == run[-1]:
            continue
        pts = [xy(m) for m in run]
        keep = rdp(pts, [], walls_prep, region_prep, eps=RUN_EPS)
        if len(keep) == len(run):
            continue
        kept = [run[k] for k in keep]
        if any(kept[k + 1] in edges.get(kept[k], {}) and keep[k + 1] - keep[k] > 1 for k in range(len(kept) - 1)):
            continue    # would duplicate an existing edge (a small loop); leave as is
        for k in range(1, len(run) - 1):
            if k not in keep:
                drop(run[k])
                st["bends_removed"] += 1
        for a, b in zip(kept, kept[1:]):
            link(a, b)

    # 4. prune dead-end stubs that lead nowhere
    changed = True
    while changed:
        changed = False
        for n in sorted(nodes):
            if n in nodes and free_node(n) and len(edges.get(n, {})) == 1:
                drop(n)
                st["stubs_pruned"] += 1
                changed = True
    for n in [n for n in nodes if free_node(n) and not edges.get(n)]:
        drop(n)

    # 5. shortcuts across open space: where the graph path from a doorway to a corridor
    # node is much longer than the straight line and that line is clear, add it. The
    # corridor network keeps only repairs of gaps in the network (a path over
    # CORRIDOR_REPAIR_RATIO times the straight line), not corner cuts
    import heapq
    ratio = CORRIDOR_REPAIR_RATIO if BUILDER == "corridor" else SHORTCUT_RATIO
    pairs_max = DOOR_PAIRS_MAX   # in corridor mode these too must repair a gap (ratio above)
    net = [n for n in sorted(nodes) if free_node(n)]
    for d in sorted(door_nodes):
        if d not in nodes:
            continue
        dist, q = {d: 0.0}, [(0.0, d)]
        while q:
            g, u = heapq.heappop(q)
            if g > dist[u] or g > SHORTCUT_REACH * ratio:
                continue
            for v, (w, _) in edges[u].items():
                if g + w < dist.get(v, math.inf):
                    dist[v] = g + w
                    heapq.heappush(q, (g + w, v))
        # to corridor nodes (at most SHORTCUT_MAX) and to other doorways (at most
        # DOOR_PAIRS_MAX): two doors facing the same open area should see each other
        for targets, limit, key in ((net, SHORTCUT_MAX, "shortcuts"),
                                    (sorted(m for m in door_nodes if m in nodes and m > d), pairs_max, "door_pairs")):
            cands = []
            for n in targets:
                s_ = math.dist(xy(d), xy(n))
                if 3.0 <= s_ <= SHORTCUT_REACH and dist.get(n, math.inf) > ratio * s_:
                    cands.append((dist.get(n, 1e9) - s_, n))
            added = 0
            for _gain, n in sorted(cands, reverse=True):
                if added >= limit:
                    break
                if n not in edges[d] and ok(xy(d), xy(n)) and \
                        (no_go is None or not no_go.intersects(LineString([xy(d), xy(n)]))):
                    link(d, n, "shortcut" if key == "shortcuts" else "door_pair")
                    added += 1
                    st[key] += 1
    return st


# ---------------------------------------------------------------- open areas
def _outside_owner(pt, polys, types, ids):
    """Space a node outside every space is filed under. The app treats every node with a
    room's id as that room, so such nodes go to the nearest circulation space (or, on a
    floor without one, the nearest space people may pass through), never to a room."""
    for allowed in (NAV_WALK, PASS_THROUGH, None):
        cand = [k for k in range(len(polys)) if allowed is None or types[k] in allowed]
        if cand:
            return min(cand, key=lambda k: (polys[k].distance(pt), ids[k]))
OPEN_RADIUS = 4.0     # an open area (deck, atrium, lobby) fits a circle this big (m)
OPEN_NEAREST = 6      # each node in an open area links to this many nearest visible nodes
OPEN_REACH = 40.0     # ... within this distance (m)


def _open_areas(nodes, edges, ids, polys, types, walls, region, region_prep, walls_prep, no_go):
    """Visibility graph in wide open areas: nodes at the area's inside corners plus the
    nodes already there (doorways, centreline), each joined to its nearest visible
    neighbours. Shortest paths across an open area bend only at corners, so routes
    across decks and atria become near-straight. Returns figures for the report."""
    st = defaultdict(int)
    solid = [p.buffer(0.2) for p, t in zip(polys, types) if t not in NAV_WALK]
    open_ = region.difference(walls.buffer(0.45))
    if solid:
        open_ = open_.difference(unary_union(solid))
    pieces = [g for g in getattr(open_, "geoms", [open_]) if g.geom_type == "Polygon" and g.area > 100]
    pieces = [g for g in pieces if shapely.maximum_inscribed_circle(g, 0.25).length >= OPEN_RADIUS]
    if not pieces:
        return st
    xy = lambda n: nodes[n][1:]
    names = sorted(nodes)
    for piece in pieces:
        zone = piece.buffer(1.0)
        shapely.prepare(zone)
        members = [n for n in names if zone.contains(Point(xy(n)))]
        made = set()
        # inside corners: vertices where the chord between neighbours leaves the area
        simple = piece.simplify(0.25)
        corners = []
        for ring in [simple.exterior] + list(simple.interiors):
            pts = list(ring.coords)[:-1]
            for k, p in enumerate(pts):
                a, b = pts[k - 1], pts[(k + 1) % len(pts)]
                if not simple.covers(Point((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)):
                    corners.append(p)
        for x, y in corners:
            pt = Point(x, y)
            rid = _outside_owner(pt, polys, types, ids)
            nid = stable_id("node", ids[rid], "corner", f"{x:.2f},{y:.2f}")
            if nid not in nodes:
                nodes[nid] = (ids[rid], x, y)
                members.append(nid)
                made.add(nid)
                st["open_area_corners"] += 1
        members = sorted(set(members))
        P = np.array([xy(n) for n in members])
        for i, a in enumerate(members):
            d = np.linalg.norm(P - P[i], axis=1)
            found = 0
            for j in np.argsort(d)[1:]:
                if d[j] > OPEN_REACH or found >= OPEN_NEAREST:
                    break
                b = members[int(j)]
                seg = LineString([xy(a), xy(b)])
                if b in edges.get(a, {}):
                    found += 1
                    continue
                if zone.covers(seg) and _clear(seg, walls_prep, region_prep) and \
                        (no_go is None or not no_go.intersects(seg)):
                    dd = float(d[j])
                    edges[a][b] = (dd, "open_area")
                    edges[b][a] = (dd, "open_area")
                    found += 1
                    st["open_area_links"] += 1
        for n in sorted(made):       # corners that saw nothing are dropped
            if n in nodes and not edges.get(n):
                nodes.pop(n)
                edges.pop(n, None)
                st["open_area_corners"] -= 1
        st["open_areas"] += 1
    return st


# ---------------------------------------------------------------- openings
# circulation for the graph builder: the export's corridor types plus parking decks,
# which get a centreline like a corridor
NAV_WALK = g0.WALK | {"Parking"}
BUILDER = "corridor"     # "corridor" (shared segments with width), "visibility" or "centreline"
CORRIDOR_REPAIR_RATIO = 2.0  # corridor network: a shortcut only repairs a gap this bad
CORRIDOR_JUNCTION = 1.5  # corridor network: nodes closer than this merge into one junction (m)
GUARD_PRIVATE = True  # open-space links may not cross rooms outside PASS_THROUGH
# spaces a route may pass through (in one door, out another); other rooms are only
# entered, so routes never cut through offices, labs, stairwells or plant rooms
PASS_THROUGH = NAV_WALK | {"Default", "Dining", "Study", "Library", "Food", ""}


def _openings(free, owner, walk, types, anchor, room_paths, sk, joins, G, res):
    """Openings that the rooms' main paths do not use.

    An opening is a connected piece of free cells in a wall band (owner -1, not
    corridor) or where two spaces touch directly. For each opening of room i not on i's
    main path, returns pixel paths that start at the opening's middle cell: to i's node
    (inside i), and to the other side (room j's node inside j, or the corridor network).
    """
    H, W = free.shape
    contact = np.zeros_like(free)
    for dr, dc in ((0, 1), (1, 0)):
        a = owner[: H - dr, : W - dc]
        b = owner[dr:, dc:]
        fa = free[: H - dr, : W - dc] & free[dr:, dc:]
        m = fa & (a >= 0) & (b >= 0) & (a != b)
        contact[: H - dr, : W - dc] |= m
        contact[dr:, dc:] |= m
    band = free & (owner < 0) & ~walk
    mask = band | contact
    lab, n = ndimage.label(mask, structure=np.ones((3, 3)))
    if n == 0:
        return []
    is_walk = np.zeros(len(types) + 1, bool)
    is_walk[:-1] = [t in NAV_WALK for t in types]
    walkish = walk | (free & (owner >= 0) & is_walk[owner])
    # one search from the corridor network over corridor and opening cells
    net = list(zip(*np.nonzero(sk)))
    for p in joins:
        net.extend(p)
    m_net = cum_net = None
    if net:
        c = np.where(walkish | mask, 1.0, np.inf)
        m_net = MCP_Geometric(c, fully_connected=True)
        cum_net, _ = m_net.find_costs(net)
    used = defaultdict(set)              # room -> opening labels on its main path
    for i, path in room_paths.items():
        for p in path:
            if lab[p]:
                used[i].add(lab[p])
    objs = ndimage.find_objects(lab)
    out, room_mcp = [], {}
    max_cells = int(3.0 / (res * res))   # larger pieces are not doorways
    for k in range(1, n + 1):
        sl = objs[k - 1]
        r0, r1 = max(sl[0].start - 1, 0), min(sl[0].stop + 1, H)
        c0, c1 = max(sl[1].start - 1, 0), min(sl[1].stop + 1, W)
        sub = lab[r0:r1, c0:c1] == k
        cells = np.argwhere(sub)
        if len(cells) > max_cells:
            continue
        dil = ndimage.binary_dilation(sub, structure=np.ones((3, 3)))
        ow = owner[r0:r1, c0:c1][dil & free[r0:r1, c0:c1]]
        rooms_here = sorted({int(o) for o in ow if o >= 0 and not is_walk[o]})
        touches_walk = bool((walkish[r0:r1, c0:c1] & dil).any())
        if len(rooms_here) + touches_walk < 2:
            continue
        new_for = [i for i in rooms_here if i in anchor and k not in used[i]]
        if not new_for:
            continue
        # a door between private rooms that each have their own way to the network is
        # left out: it would only let routes cut through someone's room
        if not touches_walk and all(types[i] not in PASS_THROUGH and i in room_paths for i in rooms_here):
            continue
        cy, cx = cells.mean(axis=0)
        mid = cells[np.argmin(((cells - (cy, cx)) ** 2).sum(axis=1))]
        mid = (int(mid[0] + r0), int(mid[1] + c0))
        pieces = []
        # a private room's extra door onto circulation is reached from the corridor but is
        # not joined through the room: routes can end at that door, never pass through
        private_door = (touches_walk and len(rooms_here) == 1 and types[rooms_here[0]] not in PASS_THROUGH)
        for i in ([] if private_door else rooms_here):
            if i not in anchor:
                continue
            if touches_walk and types[i] not in PASS_THROUGH and i in room_paths:
                continue      # a private room with its own path is never crossed via this opening
            if i not in room_mcp:
                ar, ac = anchor[i]
                ys, xs = np.nonzero(owner == i)
                pad = int(2 / res)
                R0, R1 = max(ys.min() - pad, 0), min(ys.max() + pad + 1, H)
                C0, C1 = max(xs.min() - pad, 0), min(xs.max() + pad + 1, W)
                cc = np.where(((owner[R0:R1, C0:C1] == i) | mask[R0:R1, C0:C1]) & free[R0:R1, C0:C1], 1.0, np.inf)
                mm = MCP_Geometric(cc, fully_connected=True)
                cum, _ = mm.find_costs([(ar - R0, ac - C0)])
                room_mcp[i] = (mm, cum, R0, C0)
            mm, cum, R0, C0 = room_mcp[i]
            lr, lc = mid[0] - R0, mid[1] - C0
            if 0 <= lr < cum.shape[0] and 0 <= lc < cum.shape[1] and np.isfinite(cum[lr, lc]):
                pieces.append([(r + R0, c + C0) for r, c in mm.traceback((lr, lc))][::-1])
        if touches_walk and m_net is not None and np.isfinite(cum_net[mid]):
            pieces.append(m_net.traceback(mid)[::-1])
        if pieces and len(pieces) == 1 and touches_walk:      # only the corridor side is left
            out.append(("private_door", pieces, rooms_here[0]))
        elif len(pieces) >= 2:
            out.append(("walk" if touches_walk else "room", pieces, rooms_here[0] if rooms_here else None))
    return out


def _legacy_tidy(nodes, edges, room_node, door_nodes, room_side, rooms, geom, ids, polys, types,
                 walls, region, region_tol, walls_prep, node, G, stats):
    """The centreline graph's tidying, shortcuts and open-area links (BUILDER "centreline")."""
    protected = set(room_node.values()) | door_nodes
    # every circulation space keeps one node (stair landings, entrances and cross-building
    # joins attach to circulation nodes): its busiest node nearest its centre
    deg = {n: len(edges.get(n, {})) for n in nodes}
    by_walk = defaultdict(list)
    for n, (rid, x, y) in nodes.items():
        if rooms[rid]["type"] in NAV_WALK:
            by_walk[rid].append(n)
    for rid, ns in sorted(by_walk.items()):
        c = geom[rid].representative_point()
        protected.add(min(ns, key=lambda n: (-min(deg[n], 3), math.dist(nodes[n][1:], (c.x, c.y)), n)))
    # open-space links never cross a room people should not walk through
    private = [polys[i].buffer(-0.3) for i in range(len(ids)) if types[i] not in PASS_THROUGH] if GUARD_PRIVATE else []
    no_go = unary_union([p for p in private if not p.is_empty]) if private else None
    if no_go is not None:
        shapely.prepare(no_go)
    tidy_stats = tidy(nodes, edges, protected, door_nodes, room_side, walls_prep, region_tol, node, G, no_go)
    for k, v in tidy_stats.items():
        stats[k] += v
    for k, v in _open_areas(nodes, edges, ids, polys, types, walls, region, region_tol, walls_prep, no_go).items():
        stats[k] += v



# ---------------------------------------------------------------- main
DEBUG = None    # set to a dict to receive the floor's grid and walkable raster (QA tools)


def _plausible_outline(outline, polys):
    """The gross outline is used only if it covers nearly all spaces and is not tiny."""
    if outline is None or outline.is_empty:
        return None
    merged = unary_union([p.buffer(0) for p in polys])
    if outline.area < merged.area or outline.buffer(0.5).intersection(merged).area < 0.9 * merged.area:
        return None
    return outline.buffer(0)


def _deck(polys, types, accepted, outline):
    """Floors without drawn walls whose outline is mostly unlisted floor area (a garage
    deck): every unlinked room and every circulation space opens onto that area at the
    middle of its longest edge facing it (an inferred door). Returns the portal points,
    or None when the floor is not deck-like."""
    if outline is None:
        return None
    spaces = unary_union([p.buffer(0.3, join_style="mitre") for p in polys])
    open_area = outline.difference(spaces)
    walk_area = sum(p.area for p, t in zip(polys, types) if t in NAV_WALK)
    if open_area.area < 25 or open_area.area < 5 * walk_area:
        return None
    linked = {i for k in accepted for i in k}
    out = []
    for i, p in enumerate(polys):
        if i in linked and types[i] not in NAV_WALK:
            continue
        seg = p.boundary.intersection(open_area.buffer(0.5))
        parts = [g for g in getattr(seg, "geoms", [seg]) if g.geom_type == "LineString"]
        best = max(parts, key=lambda g: g.length, default=None)
        if best is not None and best.length >= 0.8:
            out.append(best.interpolate(0.5, normalized=True))
    return out


def floor_graph(code, level, rooms, geom, door_pts, wall_lines=None, door_lines=None, outline=None, res=None):
    ids, polys, types, accepted = g0.room_links(rooms, geom, door_pts)
    stats = defaultdict(int)
    if not ids:
        return {}, {}, dict(stats), {}, {}, {}, []
    # the gross outline is used only on floors without drawn walls (garage decks): with
    # walls, unlisted area inside the outline is mostly voids, shafts and atria
    outline = None if wall_lines else _plausible_outline(outline, polys)
    portals = [v[1] for v in accepted.values()]
    deck = None if wall_lines else _deck(polys, types, accepted, outline)
    if deck is not None:
        stats["inferred_deck_doors"] = len(deck)
        portals += deck
    else:
        outline = None      # the outline is used only as a deck
    stats["outline_used"] = int(outline is not None)
    walls, source = _obstacles(polys, wall_lines or [], door_lines or [], portals)
    region = _region(polys, door_lines or [], walled=bool(wall_lines), outline=outline)
    area = region.area
    res = res or max(0.15, math.sqrt(area / 1.2e6))
    G = Grid(region, res)
    walls_prep = walls.buffer(0)
    shapely.prepare(walls_prep)
    region_tol = region.buffer(0.05)
    shapely.prepare(region_tol)
    # walls grown by one cell: a step between two free cells (<= res*sqrt2 long) then
    # stays at least res/sqrt2 from every wall point, so traced chains never touch a wall
    free = G.mask(region) & ~G.mask(_obstacles(polys, wall_lines or [], door_lines or [], portals, res)[0])
    stats["wall_source_drawing"] = int(source == "drawing")

    # room ownership of every cell (index into ids, -1 = gap/wall band)
    owner = np.full(free.shape, -1, int)
    for i, p in enumerate(polys):
        m = G.mask(p)
        owner[m & (owner < 0)] = i
    walk_idx = [i for i, t in enumerate(types) if t in NAV_WALK]
    walk_geom = unary_union([polys[i] for i in walk_idx]).buffer(CLOSE).buffer(-CLOSE) if walk_idx else None
    walk = free & G.mask(walk_geom) if walk_geom is not None else np.zeros_like(free)
    # open space inside the drawn walls that no FMS space covers is circulation
    # (corridors missing from the inventory); thin wall bands are removed by an opening
    # Without drawn walls, unlisted area counts only on deck-like floors; elsewhere it is
    # mostly the gaps between space outlines.
    unl = free & (owner < 0)
    r = max(1, int(round(0.4 / res)))
    unl = ndimage.binary_opening(unl, structure=np.ones((2 * r + 1, 2 * r + 1)))
    if source == "drawing" or deck is not None:
        stats["unlabelled_walk_m2"] = int(unl.sum() * res * res)
        walk = walk | unl
    # keep only walk components that are big enough to carry a centreline
    if walk.any():
        lab, n = ndimage.label(walk, structure=np.ones((3, 3)))
        sizes = ndimage.sum(np.ones_like(lab), lab, index=np.arange(1, n + 1))
        walk = np.isin(lab, 1 + np.nonzero(sizes * res * res >= 1.0)[0])
    sk = skeletonize(walk) if walk.any() else np.zeros_like(free)
    if sk.any():
        sk = _prune(sk, int(SPUR / res))

    # each room's anchor: the free cell of the room farthest from walls/edges
    dist = ndimage.distance_transform_edt(free)
    anchor = {}
    for i in range(len(ids)):
        if types[i] in NAV_WALK:
            continue
        m = (owner == i) & free
        if not m.any():
            stats["room_no_free_cell"] += 1
            continue
        k = np.argmax(np.where(m, dist, -1))
        anchor[i] = np.unravel_index(k, m.shape)

    # every connected piece of walkable space needs a seed: its corridor centreline, else
    # its stairs/elevators, else its largest room (suites and corridor-less floors)
    fl, nf = ndimage.label(free, structure=np.ones((3, 3)))
    seeded = set(np.unique(fl[sk])) - {0}
    by_comp = defaultdict(list)
    for i, a in anchor.items():
        by_comp[fl[a]].append(i)
    for comp, members in sorted(by_comp.items()):
        if comp in seeded or comp == 0:
            continue
        vert = [i for i in members if types[i] in g0.VERTICAL]
        for i in vert or [max(members, key=lambda i: polys[i].area)]:
            sk[anchor[i]] = True
        stats["seeded_pieces"] += 1
    # join skeleton islands through free space where possible
    lab, n = ndimage.label(sk, structure=np.ones((3, 3)))
    joins = []
    base = np.where(free, OTHER_ROOM, np.inf)
    base[walk] = WALK_COST
    joined = set()
    if n >= 1:
        sizes = ndimage.sum(np.ones_like(lab), lab, index=np.arange(1, n + 1))
        joined = {int(np.argmax(sizes)) + 1}       # start from the largest network
    if n > 1:
        comp_of = lab
        while True:
            starts = list(zip(*np.nonzero(np.isin(comp_of, list(joined)))))
            mcp = MCP_Geometric(base, fully_connected=True)
            cum, _ = mcp.find_costs(starts)
            rest = [c for c in range(1, n + 1) if c not in joined]
            if not rest:
                break
            best = None
            for c in rest:
                cells = np.argwhere(comp_of == c)
                costs = cum[cells[:, 0], cells[:, 1]]
                k = int(np.argmin(costs))
                if np.isfinite(costs[k]) and (best is None or costs[k] < best[0]):
                    best = (costs[k], c, tuple(cells[k]))
            if best is None:
                stats["walk_islands_unjoined"] += len(rest)
                break
            joins.append(mcp.traceback(best[2]))
            joined.add(best[1])
            stats["walk_islands_joined"] += 1

    # room paths from the network: one least-cost search; inside any room a step costs
    # OTHER_ROOM, so a path stays in corridors and enters its room by the nearest opening,
    # and only passes through another room (a suite) when there is no other way
    cost = base.copy()
    cost[(owner >= 0) & free & ~walk] = OTHER_ROOM
    starts = list(zip(*np.nonzero(sk)))
    for path in joins:
        starts.extend(path)
    room_paths = {}
    # rooms attach to the main network (the largest one plus every island joined to it)
    # whenever a path exists; other islands are only a fallback
    main = list(zip(*np.nonzero(np.isin(lab, list(joined))))) if joined else []
    for path in joins:
        main.extend(path)
    todo = [i for i in anchor]
    for group in (main, starts):
        if not group or not todo:
            continue
        m = MCP_Geometric(cost, fully_connected=True)
        cum, _ = m.find_costs(group)
        left = []
        for i in todo:
            a = anchor[i]
            if sk[a]:
                room_paths[i] = [a]
            elif np.isfinite(cum[a]):
                room_paths[i] = m.traceback(a)[::-1]   # anchor ... network
                others = {owner[p] for p in room_paths[i]} - {i, -1} - set(walk_idx)
                if others:
                    stats["paths_through_other_room"] += 1
            else:
                left.append(i)
        todo = left
    stats["rooms_unreachable"] += len(todo)

    # assemble: nodes on kept pixels
    nodes, edges = {}, defaultdict(dict)
    node_at = {}

    def rid_at(p):
        o = owner[p]
        if o >= 0:
            return ids[o]
        x, y = G.xy(*p)
        return ids[_outside_owner(Point(x, y), polys, types, ids)]

    def node(p, rid=None):
        if p in node_at:
            return node_at[p]
        x, y = G.xy(*p)
        rid = rid or rid_at(p)
        nid = stable_id("node", rid, "nav", f"{x:.2f},{y:.2f}")
        nodes[nid] = (rid, x, y)
        node_at[p] = nid
        return nid

    def link(a, b):
        if a == b:
            return
        d = math.dist(nodes[a][1:], nodes[b][1:])
        edges[a][b] = (d, None)
        edges[b][a] = (d, None)

    def chain(pix, keep_pix=()):
        pts = [G.xy(*p) for p in pix]
        keep = [k for k, p in enumerate(pix) if p in keep_pix]
        idx = rdp(pts, keep, walls_prep, region_tol)
        ns = [node(pix[k]) for k in idx]
        for a, b in zip(ns, ns[1:]):
            link(a, b)
        return ns

    def doorway(i, path):
        """Index of the doorway on a room path: the middle of the first run of cells
        outside room i (the wall gap), else the first cell outside it."""
        k = next((k for k, p in enumerate(path) if owner[p] != i), None)
        if k is None:
            return None
        e = k
        while e < len(path) and owner[path[e]] < 0:
            e += 1
        return (k + e - 1) // 2 if e > k else k

    attach = {p[-1] for p in room_paths.values()} | {p[0] for p in joins} | {p[-1] for p in joins}
    room_node, door_nodes, room_side = {}, set(), {}
    for i, path in room_paths.items():
        room_node[i] = node(path[0], ids[i])
    keep_pix = attach | set(node_at)
    corridor_nodes = set()
    for ch in _branches(sk):
        corridor_nodes.update(chain(ch, keep_pix))
    for path in joins:
        corridor_nodes.update(chain(path, keep_pix))
    for i, path in room_paths.items():
        if len(path) > 1:
            k = doorway(i, path)
            keep = {path[0], path[-1]} | ({path[k]} if k else set())
            ns = chain(path, keep)
            if k:
                d = node_at[path[k]]
                if d not in corridor_nodes and d not in room_node.values():
                    door_nodes.add(d)
                    nodes[d] = (ids[i],) + nodes[d][1:]      # a doorway belongs to its room
                    j = ns.index(d)
                    room_side[d] = ns[j - 1]
    # every other opening of a room: a doorway node in the middle of the opening, joined
    # to whatever is on the other side and, for spaces people pass through and for
    # suites, to the room's node through the room
    extra = _openings(free, owner, walk, types, anchor, room_paths, sk, joins, G, res)
    corr_list = sorted(corridor_nodes)
    corr_xy = np.array([nodes[n][1:] for n in corr_list]) if corr_list else None
    for kind, pieces, door_room in extra:
        ns_all = []
        for pix in pieces:
            ns_all.append(chain(pix, {pix[0], pix[-1]}))
            # a path that ends on the simplified centreline ends between its nodes: join
            # that end to the nearest corridor node it can see
            end = ns_all[-1][-1]
            if corr_xy is not None and end not in corridor_nodes and len(edges.get(end, {})) <= 1:
                dd = np.linalg.norm(corr_xy - np.array(nodes[end][1:]), axis=1)
                for k in np.argsort(dd)[:8]:
                    m = corr_list[int(k)]
                    if m != end and _clear(LineString([nodes[end][1:], nodes[m][1:]]), walls_prep, region_tol):
                        link(end, m)
                        stats["opening_ends_joined"] += 1
                        break
        d = node_at[pieces[0][0]]
        if d not in corridor_nodes and d not in room_node.values():
            door_nodes.add(d)
            if door_room is not None:
                nodes[d] = (ids[door_room],) + nodes[d][1:]
            if kind == "walk" and len(pieces) == 2 and len(ns_all[0]) > 1:
                room_side.setdefault(d, ns_all[0][1])    # lets the spoke be straightened
        stats["extra_openings_" + kind] += 1
    # rooms with no path keep a node so they still exist in the dataset (no edges)
    for i in range(len(ids)):
        if types[i] not in NAV_WALK and i not in room_node:
            p = polys[i].representative_point()
            nid = stable_id("node", ids[i], "room", f"{p.x:.2f},{p.y:.2f}")
            nodes[nid] = (ids[i], p.x, p.y)
            room_node[i] = nid
            stats["isolated_rooms"] += 1

    if BUILDER == "visibility":
        from . import visgraph
        rn_old = {i: n for i, n in room_node.items() if edges.get(n)}
        nodes, edges, room_node, door_nodes, vst = visgraph.build(
            ids, polys, types, region, walls, walls_prep, region_tol, free, owner, walk, room_paths,
            anchor, G, PASS_THROUGH, NAV_WALK, _outside_owner, dict(nodes), {a: dict(b) for a, b in edges.items()},
            rn_old)
        for k, v in vst.items():
            stats[k] += v
        for i in range(len(ids)):       # rooms with no node at all keep one (no edges)
            if types[i] not in NAV_WALK and i not in room_node:
                p = polys[i].representative_point()
                nid = stable_id("node", ids[i], "room", f"{p.x:.2f},{p.y:.2f}")
                nodes[nid] = (ids[i], p.x, p.y)
                room_node[i] = nid
    else:
        _legacy_tidy(nodes, edges, room_node, door_nodes, room_side, rooms, geom, ids, polys, types,
                     walls, region, region_tol, walls_prep, node, G, stats)
    # evidence per room path (for reports): through a door symbol, open, outline portal, suite
    door_zone = _buf(door_lines, 0.6) if door_lines else None
    for i, path in room_paths.items():
        ln = LineString([G.xy(*p) for p in path]) if len(path) > 1 else None
        if ln is not None and door_zone is not None and ln.intersects(door_zone):
            stats["door"] += 1
        elif source == "outlines":
            stats["inferred"] += 1
        else:
            stats["open"] += 1

    # final check: no segment may touch a wall
    bad = 0
    for a, nb in edges.items():
        for b in nb:
            if a < b and walls_prep.intersects(LineString([nodes[a][1:], nodes[b][1:]])):
                bad += 1
    stats["wall_touching_edges"] = bad
    stats["door_layer"] = int(bool(door_lines))
    stats["res_m"] = round(res, 3)

    if DEBUG is not None:
        DEBUG.update(grid=G, free=free, walls=walls_prep, region=region_tol, owner=owner, ids=ids, types=types)
    walk_nodes = defaultdict(list)
    for nid, (rid, _x, _y) in nodes.items():
        if rooms[rid]["type"] in NAV_WALK:
            walk_nodes[rid].append(nid)
    rn = set(room_node.values())
    kinds = {}
    for nid in nodes:
        deg = len(edges.get(nid, {}))
        kinds[nid] = ("room" if nid in rn else "door" if nid in door_nodes else
                      "junction" if deg >= 3 else "end" if deg == 1 else "bend")
    stats["nodes"] = len(nodes)
    stats["edges"] = sum(len(v) for v in edges.values()) // 2
    segs = []
    if BUILDER == "corridor":
        from . import segments
        segs = segments.build(nodes, edges, set(room_node.values()), door_nodes, rooms, ids, polys, types,
                              free, G, region.difference(walls))
        stats["segments"] = len(segs)
    return nodes, edges, dict(stats), {ids[i]: n for i, n in room_node.items()}, dict(walk_nodes), kinds, segs
