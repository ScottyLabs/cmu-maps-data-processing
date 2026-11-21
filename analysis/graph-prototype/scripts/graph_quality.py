"""Measure how tidy the old hand-placed navigation graph is, per floor, and render one floor.

usage (dataflow environment, matplotlib available):
  uv run --with matplotlib python -I graph_quality.py <out_dir> [floor_code]
Result on 2026-11-14 (datasets/old): 126 floors, 23,190 edges, 74% diagonal (>5 deg off axis),
1,008 edge crossings, 5,640 of 26,526 nodes without a position.
"""

import json
import math
import sys
from collections import defaultdict
from pathlib import Path

from clients._s3_client import get_s3_client_singleton as g

OUT = Path(sys.argv[1])
OUT.mkdir(parents=True, exist_ok=True)
cache = OUT / "old-all-graph.json"
if cache.exists():
    graph = json.loads(cache.read_text())
else:
    c = g()
    graph = json.loads(c.client.get_object(c.bucket_name, "datasets/old/floorplans/all-graph.json").read())
    cache.write_text(json.dumps(graph))

floors = defaultdict(dict)
no_pos = 0
for nid, n in graph.items():
    if "pos" not in n or "floor" not in n:
        no_pos += 1
        continue
    f = n["floor"]
    floors[f"{f['buildingCode']}-{f['level']}"][nid] = n
print("nodes without pos/floor:", no_pos, "of", len(graph))


def angle_off_axis(a, b):
    dx, dy = b["x"] - a["x"], b["y"] - a["y"]
    if dx == 0 and dy == 0:
        return 0.0
    ang = abs(math.degrees(math.atan2(dy, dx))) % 90
    return min(ang, 90 - ang)


def segs_cross(p1, p2, p3, p4):
    def orient(a, b, c):
        return (b["x"] - a["x"]) * (c["y"] - a["y"]) - (b["y"] - a["y"]) * (c["x"] - a["x"])

    d1, d2 = orient(p3, p4, p1), orient(p3, p4, p2)
    d3, d4 = orient(p1, p2, p3), orient(p1, p2, p4)
    return (d1 * d2 < 0) and (d3 * d4 < 0)


rows = []
for code, nodes in floors.items():
    edges = set()
    for nid, n in nodes.items():
        for m in n["neighbors"]:
            if m in nodes:
                edges.add(tuple(sorted((nid, m))))
    edges = list(edges)
    if len(edges) < 5:
        continue
    diag = sum(angle_off_axis(nodes[a]["pos"], nodes[b]["pos"]) > 5 for a, b in edges)
    cross = 0
    for i in range(len(edges)):
        a, b = edges[i]
        for j in range(i + 1, len(edges)):
            c_, d = edges[j]
            if len({a, b, c_, d}) < 4:
                continue
            if segs_cross(nodes[a]["pos"], nodes[b]["pos"], nodes[c_]["pos"], nodes[d]["pos"]):
                cross += 1
    dangling = sum(n["neighbors"] == {} for n in nodes.values())
    rows.append((code, len(nodes), len(edges), diag / len(edges), cross, dangling))

rows.sort(key=lambda r: -r[2])
tot_e = sum(r[2] for r in rows)
tot_d = sum(r[3] * r[2] for r in rows)
tot_x = sum(r[4] for r in rows)
print(f"floors={len(rows)} edges={tot_e} diagonal(>5deg off axis)={tot_d / tot_e:.0%} crossings={tot_x}")
print(f"{'floor':8} {'nodes':>5} {'edges':>5} {'diag%':>6} {'cross':>5} {'isolated':>8}")
for r in rows[:25]:
    print(f"{r[0]:8} {r[1]:5} {r[2]:5} {r[3]:6.0%} {r[4]:5} {r[5]:8}")

# Render one floor for inspection
target = sys.argv[2] if len(sys.argv) > 2 else rows[0][0]
nodes = floors[target]
try:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(14, 10))
    for nid, n in nodes.items():
        for m in n["neighbors"]:
            if m in nodes and nid < m:
                a, b = n["pos"], nodes[m]["pos"]
                off = angle_off_axis(a, b) > 5
                ax.plot([a["x"], b["x"]], [a["y"], b["y"]], color="red" if off else "black", lw=1.2)
    xs = [n["pos"]["x"] for n in nodes.values()]
    ys = [n["pos"]["y"] for n in nodes.values()]
    ax.scatter(xs, ys, s=6, color="blue", zorder=3)
    ax.set_aspect("equal")
    ax.invert_yaxis()
    ax.set_title(f"{target}: black = axis-aligned edge, red = diagonal edge")
    fig.savefig(OUT / f"{target}.png", dpi=110, bbox_inches="tight")
    print("rendered", OUT / f"{target}.png")
except ImportError:
    print("matplotlib unavailable; skipped render")
