"""Candidate-pose comparison sheets for buildings whose footprint fit is ambiguous."""
from __future__ import annotations

import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from . import geo, shapes
from .common import BUILD, floor_sort_key, read_json
from .render import _entr, draw_context, draw_floor


def sheet(fids, out, ncand=2):
    fig, axes = plt.subplots(len(fids), ncand, figsize=(6.5 * ncand, 6.2 * len(fids)), squeeze=False)
    for row, fid in enumerate(fids):
        g = read_json(BUILD / "georef" / f"{fid}.json")
        floors = shapes.load_floors(fid)
        ff = g["footprint_fit"]
        levels = [lv for lv in sorted(floors, key=floor_sort_key) if g["floors"].get(lv)]
        show = "1" if "1" in levels else ff["reference_floor"]
        cur = geo.Rigid.from_dict(g["floors"][ff["reference_floor"]]["transform"])
        chosen = geo.Rigid.from_dict(ff["candidates"][ff["chosen"]]) if not ff.get("override") or "theta" not in ff else cur
        fp = shapes.footprint(g["codes"][0])
        b = fp.buffer(22).bounds
        for col in range(ncand):
            ax = axes[row][col]
            if col >= len(ff["candidates"]):
                ax.axis("off"); continue
            c = ff["candidates"][col]
            base = geo.Rigid.from_dict(c)
            t = base.compose(chosen.inverse()).compose(geo.Rigid.from_dict(g["floors"][show]["transform"]))
            ax.set_xlim(b[0], b[2]); ax.set_ylim(b[1], b[3]); ax.set_aspect("equal"); ax.set_xticks([]); ax.set_yticks([])
            draw_context(ax, b, g["codes"])
            draw_floor(ax, floors[show], t, labels=True, alpha=0.85)
            from . import doorcheck
            from shapely.ops import unary_union as _uu
            att = doorcheck.attach_points(_uu([shapes.footprint(cc) for cc in g["codes"]]))
            if att:
                ax.scatter([p[0] for p in att], [p[1] for p in att], marker="o", s=90, facecolors="none", edgecolors="magenta", linewidths=2, zorder=10)
            lines, _e = doorcheck.walkways()
            for ln in lines:
                if ln.distance(fp) < 40:
                    xs, ys = ln.xy
                    ax.plot(xs, ys, color="magenta", lw=0.8, alpha=0.6, zorder=2)
            ents = [p for code in g["codes"] for p in _entr(code)]
            if ents:
                ax.scatter([p[0] for p in ents], [p[1] for p in ents], marker="*", s=160, color="lime", edgecolors="k", zorder=9)
            dw = c.get("door_walkway_m")
            mark = " <- chosen" if col == ff["chosen"] else ""
            ax.set_title(f"FMS {fid} {g['codes'][0]} floor {show} | cand {col}: fit {c['fit']} chamfer {c['chamfer_m']} doors-to-walkways {dw} m{mark}", fontsize=9)
    fig.tight_layout()
    fig.savefig(out, dpi=75)
    plt.close(fig)




def campus(out):
    """Default floor of every exported building over footprints, coloured by placement tier."""
    from matplotlib.collections import LineCollection, PolyCollection

    from . import render
    from .common import OUT
    f = read_json(OUT / "floorplans" / "floorplans.json")
    b = read_json(OUT / "floorplans" / "buildings.json")
    tiers = {}
    for p in (BUILD / "georef").glob("*.json"):
        g = read_json(p)
        for c in g["codes"]:
            tiers[c] = g.get("tier")
    fig, ax = plt.subplots(figsize=(22, 17))
    segs, _ = render.outdoor_segments()
    ax.add_collection(LineCollection(segs, colors="#9ec5ee", linewidths=0.4, zorder=1))
    for code, bd in b.items():
        fp = shapes.footprint(code)
        col = {"A": "green", "B": "blue", "C": "red"}.get(tiers.get(code) if bd["floors"] else None, "gray")
        for geom in getattr(fp, "geoms", [fp]):
            x, y = geom.exterior.xy
            ax.plot(x, y, color=col, lw=1.2, zorder=5)
        ax.text(fp.centroid.x, fp.centroid.y, code, fontsize=7, ha="center", zorder=7)
        if bd["floors"]:
            rs = f[code][bd["defaultFloor"]].values()
            polys = [[geo.to_local(c["latitude"], c["longitude"]) for c in r["coordinates"][0]] for r in rs]
            ax.add_collection(PolyCollection(polys, facecolors=[render.COLORS.get(r["type"], "#f7f1e3") for r in rs],
                                             edgecolors="#444", linewidths=0.15, zorder=3))
    ax.set_xlim(-720, 540); ax.set_ylim(-330, 620); ax.set_aspect("equal"); ax.set_xticks([]); ax.set_yticks([])
    ax.set_title("Default floor of every exported building. Outline: green = tier A (historical room control), "
                 "blue = tier B (clear footprint fit), red = tier C (orientation unconfirmed), gray = no floors exported")
    fig.tight_layout()
    fig.savefig(out, dpi=80)
    plt.close(fig)


def main():
    from .common import OUT
    out = OUT / "review"
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.png"):
        old.unlink()
    campus(out / "campus-overview.png")
    amb = sorted(p.stem for p in (BUILD / "georef").glob("*.json")
                 if read_json(p).get("tier") == "C" and read_json(p).get("footprint_fit"))
    for i in range(0, len(amb), 3):
        chunk = amb[i:i + 3]
        sheet(chunk, out / f"orientation-{'-'.join(chunk)}.png")
    print("review sheets:", len(amb), "buildings")


if __name__ == "__main__":
    main() if len(sys.argv) == 1 else sheet(sys.argv[2:], sys.argv[1])
