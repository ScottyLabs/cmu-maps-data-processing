"""Review renders: every floor of a building over footprints and outdoor paths."""
from __future__ import annotations

import math
import sys
from functools import lru_cache

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection, PolyCollection

from . import geo, shapes
from .common import BUILD, SOURCE, floor_sort_key, read_json

COLORS = {"Corridor": "#f4d58d", "Stairs": "#e07a5f", "Elevator": "#bc4b51", "Restroom": "#81b29a",
          "Office": "#cfe1f2", "Classroom": "#9ecae1", "Laboratory": "#c6b6e0", "Operational": "#d9d9d9",
          "Inaccessible": "#8d8d8d", "Storage": "#e5e5e5", "": "#ffffff", "Default": "#f7f1e3"}


@lru_cache(maxsize=1)
def outdoor_segments():
    g = read_json(SOURCE / "datasets" / "old" / "floorplans" / "all-graph.json")
    pts = {k: geo.to_local(v["coordinate"]["latitude"], v["coordinate"]["longitude"])
           for k, v in g.items() if v["floor"]["buildingCode"] == "outside"}
    segs = []
    for k, v in g.items():
        if k in pts:
            for n in v["neighbors"]:
                if n in pts and k < n:
                    segs.append((pts[k], pts[n]))
    return segs, pts


def draw_context(ax, bbox, codes):
    segs, _ = outdoor_segments()
    x0, y0, x1, y1 = bbox
    vis = [s for s in segs if x0 < s[0][0] < x1 and y0 < s[0][1] < y1]
    ax.add_collection(LineCollection(vis, colors="#4a90d9", linewidths=0.6, zorder=1))
    for code in list(shapes.old_buildings()) + list(shapes.osm_buildings()):
        fp = shapes.footprint(code)
        if fp.is_empty or not (x0 - 50 < fp.centroid.x < x1 + 50 and y0 - 50 < fp.centroid.y < y1 + 50):
            continue
        for g in getattr(fp, "geoms", [fp]):
            xs, ys = g.exterior.xy
            ax.plot(xs, ys, color="red" if code in codes else "#999999", lw=1.6 if code in codes else 0.7, zorder=5)
        if code not in codes:
            ax.text(fp.centroid.x, fp.centroid.y, code, fontsize=6, color="#777777", ha="center", zorder=5)


def draw_floor(ax, floor, t, labels=True, alpha=0.9):
    polys, colors = [], []
    for s in floor["spaces"]:
        polys.append(t.apply_array(s["ring"]))
        colors.append(COLORS.get(s["type"], "#f7f1e3"))
    ax.add_collection(PolyCollection(polys, facecolors=colors, edgecolors="#333333", linewidths=0.3, alpha=alpha, zorder=3))
    if labels:
        for s in floor["spaces"]:
            if s["name"] and s["area"] > 12:
                x, y = t.apply(*s["label_xy"])
                ax.text(x, y, s["name"], fontsize=3.2, ha="center", va="center", zorder=6, clip_on=True)


def render_building(fid, out=None, georef_dir="georef", candidate=None, max_floors=12):
    g = read_json(BUILD / georef_dir / f"{fid}.json")
    floors = shapes.load_floors(fid)
    levels = [lv for lv in sorted(floors, key=floor_sort_key) if g["floors"].get(lv)]
    if not levels:
        return None
    T = {lv: geo.Rigid.from_dict(g["floors"][lv]["transform"]) for lv in levels}
    if candidate is not None:
        c = g["footprint_fit"]["candidates"][candidate]
        base = geo.Rigid.from_dict(c)
        ref = T[c["ref"]]
        T = {lv: base.compose(ref.inverse()).compose(T[lv]) for lv in levels}
    xs, ys = [], []
    for lv in levels:
        for s in floors[lv]["spaces"]:
            a = T[lv].apply_array(s["ring"])
            xs += [a[:, 0].min(), a[:, 0].max()]; ys += [a[:, 1].min(), a[:, 1].max()]
    for c in g["codes"]:
        b = shapes.footprint(c).bounds
        xs += [b[0], b[2]]; ys += [b[1], b[3]]
    pad = 12
    bbox = (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
    show = levels[:max_floors]
    n = len(show) + 1
    cols = min(4, n)
    rows = math.ceil(n / cols)
    w = bbox[2] - bbox[0]; h = bbox[3] - bbox[1]
    cell = 5.2
    fig, axes = plt.subplots(rows, cols, figsize=(cols * cell, rows * cell * h / w + 0.3), squeeze=False)
    axs = axes.ravel()
    ents = [p for c in g["codes"] for p in _entr(c)]

    def setup(ax, title):
        ax.set_xlim(bbox[0], bbox[2]); ax.set_ylim(bbox[1], bbox[3]); ax.set_aspect("equal")
        ax.set_xticks([]); ax.set_yticks([]); ax.set_title(title, fontsize=8)
        draw_context(ax, bbox, g["codes"])
        if ents:
            ax.scatter([p[0] for p in ents], [p[1] for p in ents], marker="*", s=40, color="lime", edgecolors="k", linewidths=0.4, zorder=8)

    setup(axs[0], f"FMS {fid} -> {','.join(g['codes'])} tier {g.get('tier')} theta {g.get('theta')}  (N up; all floor outlines)")
    for lv in levels:
        sh = shapes.transform_geom(shapes.floor_shape(floors[lv]), T[lv])
        for geom in getattr(sh, "geoms", [sh]):
            if not geom.is_empty:
                x, y = geom.exterior.xy
                axs[0].plot(x, y, lw=0.6, zorder=4)
    for i, lv in enumerate(show, start=1):
        fi = g["floors"][lv]
        setup(axs[i], f"floor {lv}: {fi['method']} cont={fi['footprint_containment']} cores {fi['cores_aligned']}/{fi['cores']}"
              + (f" rms={fi['rms_m']}" if "rms_m" in fi else ""))
        draw_floor(axs[i], floors[lv], T[lv])
    for ax in axs[n:]:
        ax.axis("off")
    fig.tight_layout()
    out = out or BUILD / "review" / f"{fid}{'' if candidate is None else f'-cand{candidate}'}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=130)
    plt.close(fig)
    return out


def _entr(code):
    from .georef import entrance_points
    return entrance_points().get(code, [])


if __name__ == "__main__":
    for fid in sys.argv[1:]:
        print(render_building(fid))
