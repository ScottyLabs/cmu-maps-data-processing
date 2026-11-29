"""Stage 1: normalise every captured FMS floor into local metric geometry.

Output: BUILD/floors/<fms_id>/<level>.json (coordinates in metres, CAD frame, y up)
and BUILD/sources.json (one record per (site, fms_id, level) source incl. failures).
"""
from __future__ import annotations

import math
import urllib.parse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from shapely.geometry import Polygon
from shapely.validation import make_valid

from . import svg
from .common import BUILD, CAPTURES, INCH, SNAPSHOT, read_json, sha256_file, write_json

LINE_LAYERS = {
    "door": ("A-DOOR", "A-DOOR-FULL"),
    "stair": ("A-FLOR-STRS",),
    "elev": ("A-FLOR-EVTR",),
    "wall": ("A-WALL", "A-WALL-FULL-EXTR", "A-WALL-FULL-INTR"),
    "leader": ("A-SPAC-IDEN-LEDR",),
}
TEXT_LAYERS = {
    "rmno": ("A-SPAC-IDEN-RMNO", "A-AREA-IDEN-ESIM-RMNO"),
    "rmname": ("A-AREA-IDEN-ESIM-RMNAME",),
    "rmdr": ("A-SPAC-IDEN-RMDR",),
}


def layer_key(filename: str) -> str:
    name = urllib.parse.unquote(filename[len("layer-"):-len(".svg")])
    return name.split("|")[-1]


class Frame:
    """Maps SVG pixel coordinates to CAD metres using the floor's physical bounds."""

    def __init__(self, meta, viewbox):
        vb = [float(v) for v in viewbox.split()]
        self.kx = vb[2] / (meta["xmax"] - meta["xmin"])
        self.ky = vb[3] / (meta["ymax"] - meta["ymin"])
        self.k = (self.kx + self.ky) / 2
        self.xmin, self.ymin = meta["xmin"], meta["ymin"]

    def pt(self, x, y):
        return (round((self.xmin + x / self.k) * INCH, 4), round((self.ymin - y / self.k) * INCH, 4))

    def length(self, v):
        return v / self.k * INCH


def text_center(t, frame):
    """Approximate centre of a text run (anchor is baseline start)."""
    size = t["size"] or 0.0
    w = 0.56 * size * len(t["text"])
    dx, dy = w / 2, -0.36 * size
    if t.get("anchor") == "middle":
        dx = 0.0
    r = math.radians(-t["rot"])  # SVG y is down; tRot is CAD counter-clockwise
    cx = t["x"] + dx * math.cos(r) - dy * math.sin(r)
    cy = t["y"] + dx * math.sin(r) + dy * math.cos(r)
    return frame.pt(cx, cy)


def read_texts(drawing, group, frame):
    out = []
    for t in drawing.iter_texts(group):
        if not t["text"]:
            continue
        cx, cy = text_center(t, frame)
        ax, ay = frame.pt(t["x"], t["y"])
        out.append({"text": t["text"], "x": cx, "y": cy, "ax": ax, "ay": ay, "h": t["h"],
                    "size": round(frame.length(t["size"] or 0), 3)})
    return out


def ring_polygon(pts):
    if len(pts) < 3:
        return None
    poly = Polygon(pts)
    if not poly.is_valid:
        poly = make_valid(poly)
        if poly.geom_type != "Polygon":
            parts = [g for g in getattr(poly, "geoms", []) if g.geom_type == "Polygon"]
            if not parts:
                return None
            poly = max(parts, key=lambda g: g.area)
    return poly if poly.area > 0 else None


def extract_floor(job):
    cap_dir, floor, site = Path(job["cap_dir"]), job["floor"], job["site"]
    src = floor["source"]
    arts = floor["artifacts"]
    default_rel = next(a for a in arts if a.endswith("/default.svg"))
    fdir = (cap_dir / default_rel).parent
    frame = Frame(floor["metadata"], floor["drawing"]["viewBox"])
    d = svg.Drawing(fdir / "default.svg")
    groups = d.groups()

    spaces, repairs = [], []
    for el, subs in d.iter_paths(groups["FMS_SELECT"]):
        for pts, _closed in subs:
            ring = [frame.pt(x, y) for x, y in pts]
            poly = ring_polygon(ring)
            if poly is None:
                repairs.append({"handle": el.get("h"), "issue": "degenerate"})
                continue
            if list(poly.exterior.coords) != ring and not Polygon(ring).is_valid:
                repairs.append({"handle": el.get("h"), "issue": "invalid ring repaired"})
            spaces.append({
                "handle": el.get("h"),
                "ring": [[round(x, 4), round(y, 4)] for x, y in poly.exterior.coords],
                "holes": [[[round(x, 4), round(y, 4)] for x, y in r.coords] for r in poly.interiors],
                "area": round(poly.area, 3),
            })

    out = {
        "site": site, "fms_id": src["fms_id"], "level": src["level"],
        "capture": cap_dir.name, "source_url": src["url"],
        "captured_at": floor.get("captured_at"),
        "floor_id": floor["metadata"].get("floorId"),
        "svg_file": floor["metadata"].get("svgFile"),
        "default_sha256": arts[default_rel],
        "px_per_inch": round(frame.k, 6),
        "aspect_error": round(abs(frame.kx - frame.ky) / frame.k, 6),
        "bounds_m": [frame.pt(0, 0), frame.pt(float(floor["drawing"]["viewBox"].split()[2]),
                                                -float(floor["drawing"]["viewBox"].split()[3]))],
        "spaces": spaces, "repairs": repairs,
        "tags": read_texts(d, groups["A-AREA-IDEN"], frame) if "A-AREA-IDEN" in groups else [],
        "text": {k: [] for k in TEXT_LAYERS}, "lines": {k: [] for k in LINE_LAYERS},
        "exterior": [], "interior": [], "layers": [],
    }

    for f in sorted(fdir.glob("layer-*.svg")):
        key = layer_key(f.name)
        out["layers"].append(key)
        role_t = next((r for r, names in TEXT_LAYERS.items() if key in names), None)
        role_l = next((r for r, names in LINE_LAYERS.items() if key in names), None)
        if not (role_t or role_l or key in ("A-SPAC-EXTR", "A-SPAC-INTR")):
            continue
        try:
            ld = svg.Drawing(f)
        except Exception as exc:  # malformed optional layer
            out["repairs"].append({"layer": key, "issue": f"unparsed: {exc}"})
            continue
        root = ld.root
        if role_t:
            out["text"][role_t].extend(read_texts(ld, root, frame))
        if role_l or key in ("A-SPAC-EXTR", "A-SPAC-INTR"):
            segs = []
            for _el, subs in ld.iter_paths(root):
                for pts, closed in subs:
                    if len(pts) < 2:
                        continue
                    line = [list(frame.pt(x, y)) for x, y in pts]
                    if closed and line[0] != line[-1]:
                        line.append(line[0])
                    segs.append(line)
            if key == "A-SPAC-EXTR":
                out["exterior"].extend(segs)
            elif key == "A-SPAC-INTR":
                out["interior"].extend(segs)
            else:
                out["lines"][role_l].extend(segs)

    write_json(BUILD / "floors" / src["fms_id"] / f"{src['level']}.json", out, compact=True)
    return {"fms_id": src["fms_id"], "level": src["level"], "spaces": len(spaces),
            "tags": len(out["tags"]), "rmno": len(out["text"]["rmno"]),
            "repairs": len(repairs), "aspect_error": out["aspect_error"]}


def collect_sources():
    """One record per distinct (site, fms_id, level); captured wins over failed."""
    best = {}
    for cap in sorted(CAPTURES.glob(f"{SNAPSHOT}-*/capture.json")):
        j = read_json(cap)
        site = (j.get("selection") or {}).get("site")
        for fl in j.get("floors", []):
            s = fl["source"]
            key = (s["fms_id"], s["level"])
            rec = {"site": site, "fms_id": s["fms_id"], "level": s["level"], "status": fl["status"],
                   "error": fl.get("error"), "capture": cap.parent.name, "floor": fl,
                   "cap_dir": str(cap.parent)}
            old = best.get(key)
            # Prefer captured; among equals prefer the ordinary (non-inventory) workspace.
            rank = (fl["status"] == "captured", "inventory" not in cap.parent.name)
            if old is None or rank > old["_rank"]:
                if old is not None:
                    rec["duplicates"] = old.get("duplicates", []) + [old["capture"]]
                rec["_rank"] = rank
                best[key] = rec
            else:
                old.setdefault("duplicates", []).append(cap.parent.name)
    return [best[k] for k in sorted(best)]


def main():
    sources = collect_sources()
    jobs = [s for s in sources if s["status"] == "captured"]
    with ProcessPoolExecutor() as ex:
        stats = list(ex.map(extract_floor, jobs, chunksize=4))
    by = {(s["fms_id"], s["level"]): s for s in stats}
    index = []
    for s in sources:
        rec = {k: s[k] for k in ("site", "fms_id", "level", "status", "error", "capture")}
        rec["duplicates"] = s.get("duplicates", [])
        rec.update({k: v for k, v in by.get((s["fms_id"], s["level"]), {}).items()
                    if k not in ("fms_id", "level")})
        index.append(rec)
    write_json(BUILD / "sources.json", index)
    cap = [r for r in index if r["status"] == "captured"]
    print(f"sources={len(index)} captured={len(cap)} spaces={sum(r['spaces'] for r in cap)} "
          f"repairs={sum(r['repairs'] for r in cap)} max_aspect_err={max(r['aspect_error'] for r in cap)}")


if __name__ == "__main__":
    main()
