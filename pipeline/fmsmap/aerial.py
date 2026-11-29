"""Aerial photo review sheets (PASDA Allegheny County 2017, 3-inch, public).

For each building with an unconfirmed pose, fetches a photo of the site and draws
the two candidate poses of the ground floor on top of it, with exterior-door
evidence marked, so the pose that puts doors where the photo shows entrances, steps
and walkway spurs can be picked.
"""
from __future__ import annotations

import io
import subprocess
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from PIL import Image

from . import doorcheck, geo, shapes
from .common import BUILD, OUT, floor_sort_key, read_json

import os

SOURCES = {
    # Allegheny County 2017, 3-inch
    "2017": ("https://services.pasda.psu.edu/server/rest/services/pasda/AlleghenyCountyImagery2017/MapServer/export"
             "?bbox={x0},{y0},{x1},{y1}&bboxSR=4326&imageSR=3857&size={px},{px}&format=jpg&layers=show:1&f=image"),
    # PEMA statewide cycle 2, flown 2021-2023 (southwest region 2022), 6-inch
    "2022": ("https://services.pasda.psu.edu/server/rest/services/PEMAImagery2021_2023/MapServer/export"
             "?bbox={x0},{y0},{x1},{y1}&bboxSR=4326&imageSR=3857&size={px},{px}&format=jpg&layers=show:0&f=image"),
}
YEAR = os.environ.get("AERIAL_YEAR", "2022")
SERVICE = SOURCES[YEAR]
CACHE = BUILD / ("aerial" if YEAR == "2017" else f"aerial-{YEAR}")


def photo(key, cx, cy, half):
    CACHE.mkdir(parents=True, exist_ok=True)
    out = CACHE / f"{key}.jpg"
    if not out.exists():
        la0, lo0 = geo.to_geo(cx - half, cy - half)
        la1, lo1 = geo.to_geo(cx + half, cy + half)
        url = SERVICE.format(x0=lo0, y0=la0, x1=lo1, y1=la1, px=800)
        for attempt in range(4):
            r = subprocess.run(["curl", "-sS", "-m", "180", "-o", str(out), url])
            if r.returncode == 0 and out.stat().st_size > 5000:
                break
            out.unlink(missing_ok=True)
            import time
            time.sleep(5 * (attempt + 1))
        else:
            raise RuntimeError(f"aerial fetch failed for {key}")
    return Image.open(out)


def sheet(fid, out=None, ncand=2):
    g = read_json(BUILD / "georef" / f"{fid}.json")
    ff = g["footprint_fit"]
    floors = shapes.load_floors(fid)
    levels = [lv for lv in sorted(floors, key=floor_sort_key) if g["floors"].get(lv)]
    show = "1" if "1" in levels else min(levels, key=lambda lv: abs(floor_sort_key(lv)[0] - 1))
    from shapely.ops import unary_union
    fp = unary_union([shapes.footprint(c) for c in g["codes"]])
    c = fp.centroid
    b = fp.bounds
    half = max(b[2] - b[0], b[3] - b[1]) / 2 + 18
    img = photo(f"{fid}", c.x, c.y, half)
    if len({lo for lo, hi in img.getextrema()} | {hi for lo, hi in img.getextrema()}) <= 2 and img.getextrema()[0][0] > 240:
        raise RuntimeError("no imagery here (outside Allegheny County coverage)")
    chosen = geo.Rigid.from_dict(ff["candidates"][ff["chosen"]])
    doors = doorcheck.door_points({show: floors[show]})
    fig, axes = plt.subplots(1, ncand + 1, figsize=(7 * (ncand + 1), 7.2))
    ext = (c.x - half, c.x + half, c.y - half, c.y + half)
    axes[0].imshow(img, extent=ext)
    axes[0].set_title(f"FMS {fid} {','.join(g['codes'])}: aerial {YEAR}", fontsize=10)
    for col in range(ncand):
        ax = axes[col + 1]
        ax.imshow(img, extent=ext)
        if col >= len(ff["candidates"]):
            continue
        cand = ff["candidates"][col]
        t = geo.Rigid.from_dict(cand).compose(chosen.inverse()).compose(geo.Rigid.from_dict(g["floors"][show]["transform"]))
        for s in floors[show]["spaces"]:
            a = t.apply_array(s["ring"])
            circ = s["type"] in ("Corridor", "Vestibule", "Stairs", "Elevator")
            ax.fill(a[:, 0], a[:, 1], facecolor=("#ffd23f" if circ else "none"), alpha=0.45 if circ else 1,
                    edgecolor="cyan", lw=0.6)
        for lv, pts in doors.items():
            q = [t.apply(*p) for p in pts]
            ax.scatter([p[0] for p in q], [p[1] for p in q], s=30, color="red", zorder=5)
        mark = " (current)" if col == ff["chosen"] else ""
        ax.set_title(f"candidate {col}{mark}: floor {show}, yellow = circulation, red = exterior door evidence", fontsize=9)
    for ax in axes:
        ax.set_xlim(ext[0], ext[1]); ax.set_ylim(ext[2], ext[3]); ax.set_xticks([]); ax.set_yticks([])
    fig.tight_layout()
    out = out or OUT / "review" / "aerial" / f"{fid}.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    fig.savefig(buf, dpi=70, format="png")
    plt.close(fig)
    Image.open(buf).convert("RGB").save(out, quality=72, optimize=True)
    return out


def all_sheets():
    """Sheets for every building placed by footprint fit whose pose is unconfirmed or was set from a photo."""
    ids = []
    for p in sorted((BUILD / "georef").glob("*.json")):
        g = read_json(p)
        ff = g.get("footprint_fit")
        if ff and (g.get("tier") == "C" or (ff.get("review") or {}).get("evidence")):
            ids.append(g["fms_id"])
    return ids


if __name__ == "__main__":
    if not sys.argv[1:]:
        keep = {f"{f}.jpg" for f in all_sheets()}
        for old in (OUT / "review" / "aerial").glob("*.jpg"):
            if old.name not in keep:
                old.unlink()
    for f in (sys.argv[1:] or all_sheets()):
        try:
            print(sheet(f))
        except Exception as exc:
            print("failed", f, exc)
