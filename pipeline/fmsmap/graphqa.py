"""Route quality of a floor graph: path stretch against the true shortest walk.

Stretch = graph route length / shortest walk through the walkable raster (walls cut
out), room to room as the app routes: from any node of room A to any node of room B,
and the reference walk joins the same points. It may not pass through private rooms,
matching the graph's policy. So the figure measures the graph alone.
1.00 is perfect. The shortest walk comes
from fast marching (scikit-fmm), which follows any direction, not only grid moves.
"""
from __future__ import annotations

import heapq
import math
from collections import defaultdict

import numpy as np


def _dijkstra(edges, src):
    dist, q = {src: 0.0}, [(0.0, src)]
    while q:
        d, u = heapq.heappop(q)
        if d > dist[u]:
            continue
        for v, (w, _) in edges.get(u, {}).items():
            if d + w < dist.get(v, math.inf):
                dist[v] = d + w
                heapq.heappush(q, (d + w, v))
    return dist


def stretch(nodes, edges, grid, free, owner, ids, types=None, sources=16, min_m=5.0):
    """Stretch of room-to-room routes, matched the way the app matches rooms: a route may
    start at any node of room A and end at any node of room B. The shortest walk is
    measured between the two rooms' areas on the walkable raster."""
    import skfmm
    by_room = defaultdict(list)
    for n, (rid, _x, _y) in nodes.items():
        by_room[rid].append(n)
    from .navmesh import NAV_WALK
    index = {rid: k for k, rid in enumerate(ids)}
    rooms = sorted(r for r, ns in by_room.items() if r in index and any(edges.get(n) for n in ns)
                   and (types is None or types[index[r]] not in NAV_WALK))     # destinations only
    if len(rooms) < 2:
        return {"pairs": 0}
    from scipy import ndimage
    from .navmesh import PASS_THROUGH
    cells = {r: np.argwhere((owner == index[r]) & free) for r in rooms}
    rooms = [r for r in rooms if len(cells[r])]
    # the reference walk may not cut through private rooms (other than its two ends)
    private = np.zeros(free.shape, bool)
    if types is not None:
        priv_idx = [k for k, t in enumerate(types) if t not in PASS_THROUGH]
        private = np.isin(owner, priv_idx) & free
    step = max(1, len(rooms) // sources)
    vals = []
    def node_cells(r):
        out = []
        for n in by_room[r]:
            rr, cc = grid.cell(*nodes[n][1:])
            if 0 <= rr < free.shape[0] and 0 <= cc < free.shape[1] and free[rr, cc]:
                out.append((rr, cc))
        return np.array(out, dtype=int).reshape(-1, 2)

    ncell = {r: node_cells(r) for r in rooms}
    for a in rooms[::step][:sources]:
        if not len(ncell[a]):
            continue
        allowed = free & ~private
        allowed[cells[a][:, 0], cells[a][:, 1]] = True
        phi = np.ma.MaskedArray(np.ones(free.shape), mask=~allowed)
        phi[ncell[a][:, 0], ncell[a][:, 1]] = -1      # the walk starts where the app's route can
        try:
            cum = np.ma.filled(skfmm.distance(phi, dx=grid.res), np.inf)
        except ValueError:
            continue
        gd = _dijkstra_multi(edges, by_room[a])
        for b in rooms:
            if b == a:
                continue
            g = min((gd[n] for n in by_room[b] if n in gd), default=None)
            bc = ncell[b] if len(ncell[b]) else cells[b]   # ... and ends where it can
            geo = float(cum[bc[:, 0], bc[:, 1]].min())
            if not np.isfinite(geo):      # b is private: reach its edge from outside
                r0, r1 = max(bc[:, 0].min() - 1, 0), bc[:, 0].max() + 2
                c0, c1 = max(bc[:, 1].min() - 1, 0), bc[:, 1].max() + 2
                m = np.zeros((r1 - r0, c1 - c0), bool)
                m[bc[:, 0] - r0, bc[:, 1] - c0] = True
                ring = ndimage.binary_dilation(m) & ~m
                vals_ring = cum[r0:r1, c0:c1][ring]
                geo = float(vals_ring.min()) + grid.res if vals_ring.size else np.inf
            if g is not None and np.isfinite(geo) and geo >= min_m:
                vals.append(g / geo)
    if not vals:
        return {"pairs": 0}
    v = np.sort(np.array(vals))
    return {"pairs": len(v), "median": round(float(np.median(v)), 3), "p90": round(float(v[int(0.9 * (len(v) - 1))]), 3),
            "max": round(float(v[-1]), 3), "over_1_3": round(float((v > 1.3).mean()), 3)}


def _dijkstra_multi(edges, srcs):
    dist = {s: 0.0 for s in srcs}
    q = [(0.0, s) for s in srcs]
    heapq.heapify(q)
    while q:
        d, u = heapq.heappop(q)
        if d > dist[u]:
            continue
        for v, (w, _) in edges.get(u, {}).items():
            if d + w < dist.get(v, math.inf):
                dist[v] = d + w
                heapq.heappush(q, (d + w, v))
    return dist


def simplicity(nodes, edges, room_nodes, segs, pairs=60):
    """Turns and steps per route (directions module) and how much route length lies on
    corridor segments that other sampled routes also use."""
    from . import directions
    if not segs:      # no segments (other builders): every edge is its own corridor piece
        segs = [{"id": f"{a}|{b}", "kind": "corridor", "nodes": [a, b], "name": "corridor", "space": "corridor"}
                for a in sorted(edges) for b in sorted(edges[a]) if a < b]
    seg_map = {s["id"]: s for s in segs}
    eidx = directions.edge_index(seg_map)
    xy = {n: v[1:] for n, v in nodes.items()}
    junction_at = {s["nodes"][0]: s["name"] for s in segs if s["kind"] == "junction"}
    rooms_ = sorted(n for n in set(room_nodes.values()) if edges.get(n))
    if len(rooms_) < 2:
        return {}
    k = max(1, len(rooms_) // 12)
    srcs = rooms_[::k][:12]
    routes = []
    for s in srcs:
        dist, prev = {s: 0.0}, {}
        q = [(0.0, s)]
        while q:
            d, u = heapq.heappop(q)
            if d > dist[u]:
                continue
            for v, (w, _) in edges.get(u, {}).items():
                if d + w < dist.get(v, math.inf):
                    dist[v], prev[v] = d + w, u
                    heapq.heappush(q, (d + w, v))
        for t in rooms_[::max(1, len(rooms_) // 6)][:6]:
            if t != s and t in dist:
                path = [t]
                while path[-1] in prev:
                    path.append(prev[path[-1]])
                routes.append(path[::-1])
        if len(routes) >= pairs:
            break
    if not routes:
        return {}
    turns, nsteps, seg_use, seg_len = [], [], defaultdict(set), []
    for r, path in enumerate(routes):
        st = directions.steps(path, xy, seg_map, eidx, junction_at)
        turns.append(sum(1 for x in st if x["kind"].startswith("turn")))
        nsteps.append(len(st))
        lens = defaultdict(float)
        for a, b in zip(path, path[1:]):
            sid = eidx.get((a, b))
            if sid and seg_map[sid]["kind"] == "corridor":
                seg_use[sid].add(r)
                lens[sid] += math.dist(xy[a], xy[b])
        seg_len.append(lens)
    total = sum(sum(l.values()) for l in seg_len)
    shared = sum(L for r, l in enumerate(seg_len) for sid, L in l.items() if len(seg_use[sid]) >= 2)
    return {"routes_sampled": len(routes), "turns_per_route": round(float(np.mean(turns)), 2),
            "steps_per_route": round(float(np.mean(nsteps)), 2),
            "shared_length_ratio": round(shared / total, 3) if total else None}


# ---------------------------------------------------------------- campus report
_CTX = {}


def _job(key):
    from . import export, navmesh
    navmesh.DEBUG = {}
    res = export._floor_job(key)[1]
    nodes, edges, stats, rn, _wn, kinds = res[:6]
    segs = res[6] if len(res) > 6 else []
    if "grid" not in navmesh.DEBUG:
        return f"{key[0]}-{key[1]}", {"pairs": 0}
    D = navmesh.DEBUG
    q = stretch(nodes, edges, D["grid"], D["free"], D["owner"], D["ids"], D.get("types"))
    q.update(simplicity(nodes, edges, rn, segs))
    q.update(nodes=len(nodes), edges=sum(len(v) for v in edges.values()) // 2,
             wall_touching_edges=stats.get("wall_touching_edges", 0))
    return f"{key[0]}-{key[1]}", q


def main(floors=None):
    """python -m fmsmap.graphqa [CODE:LEVEL ...] -> datasets/new/reports/graph-quality.json"""
    from concurrent.futures import ProcessPoolExecutor
    from . import assemble as asm, cores, corecheck, export
    from .common import OUT, floor_sort_key, write_json
    rooms, prov, geom, placements, floor_meta, _f, _s = asm.assemble()
    cores.classify(rooms, prov, geom, floor_meta)
    corecheck.apply(rooms, geom, placements, floor_meta, prov)
    export._CTX.update(rooms=rooms, geom=geom, floor_meta=floor_meta)
    keys = [tuple(f.split(":")) for f in floors] if floors else \
        [(c, lv) for c in sorted(rooms) for lv in sorted(rooms[c], key=floor_sort_key)]
    with ProcessPoolExecutor() as ex:
        per = dict(ex.map(_job, keys, chunksize=2))
    have = [q for q in per.values() if q.get("pairs")]
    allv = {k: float(np.median([q[k] for q in have])) for k in ("median", "p90", "over_1_3")} if have else {}
    out = {"floors_measured": len(have), "pairs": sum(q["pairs"] for q in have),
           "median_of_floor_medians": round(allv.get("median", 0), 3),
           "median_of_floor_p90": round(allv.get("p90", 0), 3),
           "median_share_over_1_3": round(allv.get("over_1_3", 0), 3),
           "median_turns_per_route": round(float(np.median([q["turns_per_route"] for q in have if "turns_per_route" in q])), 2) if any("turns_per_route" in q for q in have) else None,
           "median_shared_length_ratio": round(float(np.median([q["shared_length_ratio"] for q in have if q.get("shared_length_ratio") is not None])), 3) if any(q.get("shared_length_ratio") is not None for q in have) else None,
           "worst_floors_by_p90": sorted(((q["p90"], k) for k, q in per.items() if q.get("pairs")), reverse=True)[:15],
           "per_floor": dict(sorted(per.items()))}
    if not floors:
        write_json(OUT / "reports" / "graph-quality.json", out)
    print({k: v for k, v in out.items() if k != "per_floor"})
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:] or None))
