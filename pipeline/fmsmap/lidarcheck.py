"""Settle floor-plan orientation with airborne lidar (review tool; needs network access).

    python -m fmsmap.lidarcheck            # validate on the truth set, then test tier C buildings
    python -m fmsmap.lidarcheck 256 258    # only these FMS buildings (plus the truth set)

For every building placed by footprint fit, the pose candidates (georef) are compared
with the 2019 USGS lidar (fmsmap.lidar) by two tests that need no labels:

- Height. Where upper floors cover only part of the footprint, the roof is higher over
  them. For each candidate, every roof cell gets the index of the highest floor whose
  placed outline covers it. Score: Spearman correlation between that index and the
  measured roof elevation. Only defined when the floors differ in extent (no index holds
  over 92% of the cells).
- Outline. The roof seen by the lidar (raised over 2.5 m above the ground around it, mostly
  single returns so trees drop out) against the union of the placed floors above grade.
  Score: intersection over union. The lidar roof is the building as built, including
  bays, wings and setbacks that a simplified footprint smooths away.

Buildings that share a footprint (duplex halves) or cover only part of it are skipped:
the roof there is not this drawing's alone, which both tests assume.

A test decides when its winner beats every candidate of a different orientation (rotation
more than 20 degrees apart) by a margin, with a minimum score:

    height:  rho >= 0.30 and margin >= 0.20
    outline: IoU >= 0.40 and margin >= 0.04

The thresholds were fixed on the truth set: the buildings whose pose is known from
historical room control, solved here again without that control. On it, height decided
11 buildings and outline 10, all correctly (including Fine Arts, where the footprint fit
alone picks the wrong pose). Two other tests were tried and are not used: ground slope
against exposed basements (decided only 3 truth buildings, and was fooled by sub-metre
offsets between floors of the same outline), and elevator overruns above shafts (ranked
the wrong pose first on two truth buildings).

The tool prints the scores and writes review sheets to OUT/review/lidar/<fms id>.png (the
lidar roof with every candidate's floors drawn on it). A decision is recorded only after
looking at the sheet, with `python -m fmsmap.decide FMS_ID CANDIDATE "evidence" lidar`, so a
normal pipeline run stays offline and deterministic.

`--floors` checks floors placed by cross-floor registration instead: each floor's walls
are cross-correlated with the floors above and below over shifts of up to 20 m. The
current position is confirmed when the correlation peaks within 1.5 m of it and that
peak is 1.2 times the best response further away. On 141 floors with known position
this confirmed 105 and, when the same floors were moved 5-20 m, confirmed none.
"""
from __future__ import annotations

import json
import math
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from . import geo, georef, lidar, shapes
from .common import BUILD, OUT, floor_sort_key, read_json

HEIGHT_MIN, HEIGHT_MARGIN = 0.30, 0.20
OUTLINE_MIN, OUTLINE_MARGIN = 0.40, 0.04
SAME_ORIENTATION = 20.0      # candidates closer than this in rotation are refinements of one pose


def _rig(d):
    return geo.Rigid.from_dict(d)


def candidates(fid, use_historical):
    """Footprint-fit candidates of a building and each floor's offset in the building frame."""
    r = georef.solve_building(fid, use_historical=use_historical)
    ff = r.get("footprint_fit") or {}
    cands = [_rig(c) for c in ff.get("candidates", [])]
    if len(cands) < 2:
        return None
    ch = cands[ff["chosen"]]
    frame = {lv: ch.inverse().compose(_rig(f["transform"])) for lv, f in r["floors"].items() if f}
    return {"codes": r["codes"], "cands": cands, "chosen": ff["chosen"], "frame": frame}


def _grid_xy(g):
    gx0, gy0 = g["origin"]
    H, W = g["top"].shape
    xs = gx0 + (np.arange(W) + 0.5) * g["res"]
    ys = gy0 + (np.arange(H) + 0.5) * g["res"]
    return np.meshgrid(xs, ys)


def scores(fid, c):
    """Height and outline scores of every candidate."""
    from scipy import ndimage
    from scipy.stats import spearmanr
    from shapely import contains_xy
    from shapely.ops import unary_union
    floors = shapes.load_floors(fid)
    fp = unary_union([shapes.footprint(code) for code in c["codes"]])
    order = sorted(c["frame"], key=floor_sort_key)
    above = [lv for lv in order if floor_sort_key(lv)[0] >= 1] or order
    fsh = {lv: shapes.floor_shape(floors[lv]) for lv in order}
    g = lidar.grids(f"b{fid}", *fp.bounds)
    X, Y = _grid_xy(g)
    # height
    m = contains_xy(fp.buffer(-1.5), X, Y) & (g["count"] > 0)
    px, py, z = X[m], Y[m], g["top"][m]
    # outline: the lidar roof pieces that overlap the footprint (neighbours drop out)
    roof = lidar.roof_mask(g) & contains_xy(fp.buffer(6), X, Y)
    lab, _ = ndimage.label(roof)
    keep = np.unique(lab[contains_xy(fp.buffer(-1), X, Y) & (lab > 0)])
    roof = np.isin(lab, keep[keep > 0])
    out = []
    for cand in c["cands"]:
        top = np.full(len(px), -1.0)
        for k, lv in enumerate(order):
            top[contains_xy(shapes.transform_geom(fsh[lv], cand.compose(c["frame"][lv])), px, py)] = k
        cov = top >= 0
        rho = None
        if cov.sum() > 30 and len(np.unique(top[cov])) > 1 and \
                np.bincount(top[cov].astype(int)).max() / cov.sum() < 0.92:
            rho = round(float(spearmanr(top[cov], z[cov]).statistic), 3)
        iou = None
        if roof.sum() >= 40:
            st = unary_union([shapes.transform_geom(fsh[lv], cand.compose(c["frame"][lv])) for lv in above])
            pm = contains_xy(st, X, Y)
            iou = round(float((pm & roof).sum() / (pm | roof).sum()), 4)
        out.append({"theta": round(cand.theta % 360, 2), "height_rho": rho, "outline_iou": iou})
    return out


def decide(sc, key, minimum, margin):
    """Index of the candidate a test decides for, or None."""
    vals = [(s[key], i) for i, s in enumerate(sc) if s[key] is not None]
    if not vals:
        return None
    best, i = max(vals)
    if best < minimum:
        return None
    th = sc[i]["theta"]
    others = [v for v, j in vals if abs((sc[j]["theta"] - th + 180) % 360 - 180) > SAME_ORIENTATION]
    if not others or best - max(others) < margin:
        return None          # nothing of another orientation to beat, or not by enough
    return i                 # within one orientation the best-scoring refinement


def _truth_index(c, truth):
    """Candidate matching the historically controlled pose (mean outline displacement < 6 m)."""
    floors = shapes.load_floors(c["fid"])
    ref = max(c["frame"], key=lambda lv: shapes.floor_shape(floors[lv]).area)
    sh = shapes.largest(shapes.floor_shape(floors[ref]))
    pts = np.asarray(sh.exterior.coords)
    tt = truth[ref].apply_array(pts)
    d = [float(np.linalg.norm(cand.compose(c["frame"][ref]).apply_array(pts) - tt, axis=1).mean()) for cand in c["cands"]]
    k = int(np.argmin(d))
    return k if d[k] < 6 else None


def _job(args):
    fid, truth = args
    cw = georef.crosswalk()[fid]
    if cw.get("shared_footprint") or cw.get("partial_footprint"):
        return fid, None      # the roof belongs to more than this drawing: both tests assume it does not
    c = candidates(fid, use_historical=False)
    if c is None:
        return fid, None
    c["fid"] = fid
    sc = scores(fid, c)
    res = {"codes": c["codes"], "chosen": c["chosen"], "scores": sc,
           "height": decide(sc, "height_rho", HEIGHT_MIN, HEIGHT_MARGIN),
           "outline": decide(sc, "outline_iou", OUTLINE_MIN, OUTLINE_MARGIN)}
    if truth:
        res["truth"] = _truth_index(c, {lv: _rig(t) for lv, t in truth.items()})
    sheet(fid, c, res)
    return fid, res


def sheet(fid, c, res):
    """Review sheet: lidar roof (height above ground where it is roof) with each candidate's floors."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from scipy import ndimage
    from shapely.ops import unary_union
    floors = shapes.load_floors(fid)
    fp = unary_union([shapes.footprint(code) for code in c["codes"]])
    order = sorted(c["frame"], key=floor_sort_key)
    g = lidar.grids(f"b{fid}", *fp.bounds)
    gx0, gy0 = g["origin"]
    H, W = g["top"].shape
    ext = [gx0, gx0 + W * g["res"], gy0, gy0 + H * g["res"]]
    from shapely import contains_xy
    X, Y = _grid_xy(g)
    hgt = np.where(lidar.roof_mask(g), ndimage.median_filter(g["top"], 3), np.nan)
    inb = contains_xy(fp.buffer(-1), X, Y) & ~np.isnan(hgt)
    lo, hi = np.percentile(hgt[inb], [2, 99.5]) if inb.any() else (None, None)   # stretched to this roof
    n = len(c["cands"])
    fig, axs = plt.subplots(1, n, figsize=(5.5 * n, 5.8))
    cmap = plt.get_cmap("plasma")
    bx0, by0, bx1, by1 = fp.bounds
    for i, (ax, cand) in enumerate(zip(np.atleast_1d(axs), c["cands"])):
        ax.imshow(hgt, origin="lower", extent=ext, cmap="Greys_r", vmin=lo, vmax=hi)
        for p in getattr(fp, "geoms", [fp]):
            ax.plot(*p.exterior.xy, color="cyan", lw=0.8, ls="--")
        for k, lv in enumerate(order):
            sh = shapes.transform_geom(shapes.floor_shape(floors[lv]), cand.compose(c["frame"][lv]))
            for p in getattr(sh, "geoms", [sh]):
                ax.plot(*p.exterior.xy, color=cmap(k / max(1, len(order) - 1)), lw=1.2)
        s = res["scores"][i]
        tags = [t for t, k in (("current", c["chosen"]), ("height", res["height"]), ("outline", res["outline"]),
                               ("truth", res.get("truth"))) if k == i]
        ax.set_title(f"cand {i}  {s['theta']:.1f} deg  rho {s['height_rho']}  IoU {s['outline_iou']}"
                     + (f"\n[{', '.join(tags)}]" if tags else "\n"), fontsize=9)
        ax.set_xlim(bx0 - 8, bx1 + 8)
        ax.set_ylim(by0 - 8, by1 + 8)
        ax.set_aspect("equal")
        ax.set_xticks([])
        ax.set_yticks([])
    fig.suptitle(f"FMS {fid} {' '.join(c['codes'])}: lidar roof elevation (light = high, blank = not roof) and floors "
                 "(dark = lowest, yellow = top); dashed = footprint", fontsize=9)
    d = OUT / "review" / "lidar"
    d.mkdir(parents=True, exist_ok=True)
    fig.savefig(d / f"{fid}.png", dpi=70, bbox_inches="tight")
    plt.close(fig)


def buildings():
    """Truth set (floors with historical room control) and buildings with a tier C floor."""
    pl = read_json(OUT / "reports" / "placement.json")
    truth, open_ = {}, []
    for b in pl["buildings"]:
        fl = {k: v for k, v in (b.get("floors") or {}).items() if v}
        if any(v["method"].startswith("historical-rooms") for v in fl.values()):
            truth[b["fms_id"]] = {k: v["transform"] for k, v in fl.items()}
        elif any(v["tier"] == "C" for v in fl.values()) or georef.overrides().get(b["fms_id"], {}).get("source") == "lidar":
            open_.append(b["fms_id"])
    return truth, open_


def main(argv):
    if "--floors" in argv:
        return floors_main([a for a in argv if a != "--floors"])
    truth, open_ = buildings()
    only = [a for a in argv if not a.startswith("-")]
    jobs = [(f, t) for f, t in sorted(truth.items())] + [(f, None) for f in open_ if not only or f in only]
    res = {}
    with ProcessPoolExecutor(3) as ex:
        for fid, r in ex.map(_job, jobs):
            if r is not None:
                res[fid] = r
    print("truth set (pose known from historical rooms):")
    ok = {"height": [0, 0], "outline": [0, 0]}
    for fid, r in sorted(res.items()):
        if fid not in truth or r.get("truth") is None:
            continue
        for t in ok:
            if r[t] is not None:
                ok[t][1] += 1
                ok[t][0] += int(r[t] == r["truth"]
                                or abs((r["scores"][r[t]]["theta"] - r["scores"][r["truth"]]["theta"] + 180) % 360 - 180) <= SAME_ORIENTATION)
    for t, (good, n) in ok.items():
        print(f"  {t}: decided {n}, correct {good}")
    print("buildings with unconfirmed placement:")
    for fid, r in sorted(res.items()):
        if fid in truth:
            continue
        verdict = {r[t] for t in ("height", "outline") if r[t] is not None}

        def same(i, j):
            return abs((r["scores"][i]["theta"] - r["scores"][j]["theta"] + 180) % 360 - 180) <= SAME_ORIENTATION
        if not verdict:
            txt = "undecided"
        elif not all(same(i, j) for i in verdict for j in verdict):
            txt = "conflict"
        else:
            k = min(verdict)
            txt = (f"candidate {k}" + (" (= current)" if k == r["chosen"] else
                                       " (current orientation)" if same(k, r["chosen"]) else " (CHANGE)"))
        print(f"  {fid} {' '.join(r['codes']):8s} {txt:28s}",
              " ".join(f"[{i}] {s['theta']:.0f} rho {s['height_rho']} iou {s['outline_iou']}" for i, s in enumerate(r["scores"])))
    with open(BUILD / "lidar-check.json", "w") as fh:
        json.dump(res, fh, indent=1)
    print(f"review sheets: {OUT / 'review' / 'lidar'}")


# ---------------------------------------------------------------- floors

def _wall_raster(rings, x0, y0, W, H, res):
    from scipy import ndimage
    from skimage.draw import line
    a = np.zeros((H, W), np.float32)
    for ring in rings:
        c = ((ring[:, 0] - x0) / res).astype(int)
        r = ((ring[:, 1] - y0) / res).astype(int)
        for k in range(len(ring) - 1):
            rr, cc = line(r[k], c[k], r[k + 1], c[k + 1])
            ok = (rr >= 0) & (rr < H) & (cc >= 0) & (cc < W)
            a[rr[ok], cc[ok]] = 1
    return ndimage.binary_dilation(a, iterations=1).astype(np.float32)


def wall_alignment(rings, ref, res=0.25, reach=20.0):
    """Cross-correlate a floor's walls with its neighbours' over shifts up to `reach` metres.
    Returns (peak shift, peak near the current position / best response more than 2 m away)."""
    from scipy.signal import fftconvolve
    allp = np.vstack(rings + ref)
    x0, y0 = allp.min(0) - reach - 2
    x1, y1 = allp.max(0) + reach + 2
    W, H = int((x1 - x0) / res) + 1, int((y1 - y0) / res) + 1
    A = _wall_raster(rings, x0, y0, W, H, res)
    B = _wall_raster(ref, x0, y0, W, H, res)
    cc = fftconvolve(B, A[::-1, ::-1], mode="same")
    cy, cx = (H - 1) // 2 + (H % 2 == 0), (W - 1) // 2 + (W % 2 == 0)
    m = int(reach / res)
    win = cc[cy - m:cy + m + 1, cx - m:cx + m + 1]
    k = np.unravel_index(np.argmax(win), win.shape)
    yy, xx = np.mgrid[-m:m + 1, -m:m + 1] * res
    far = np.hypot(xx, yy) > 2.0
    return ((k[1] - m) * res, (k[0] - m) * res), float(win[~far].max() / max(win[far].max(), 1e-6))


def floors_main(argv):
    """Wall alignment of the floors the shaft check downgraded (or the floors given as CODE-LEVEL)."""
    fp = read_json(OUT / "floorplans" / "floorplans.json")
    if argv:
        items = [a.split("-", 1) for a in argv]
    else:
        g = read_json(OUT / "reports" / "graph.json")
        items = [d["floor"].split("-", 1) for d in g["vertical_core_classifier"]["shaft_consistency"]["downgraded"]]

    def rings(code, lv):
        return [np.array([geo.to_local(p["latitude"], p["longitude"]) for p in r["coordinates"][0]])
                for r in fp[code][lv].values()]
    for code, lv in items:
        lvls = sorted(fp[code], key=floor_sort_key)
        i = lvls.index(lv)
        nb = [lvls[j] for j in (i - 1, i + 1) if 0 <= j < len(lvls)]
        shift, ratio = wall_alignment(rings(code, lv), [r for n in nb for r in rings(code, n)])
        ok = math.hypot(*shift) <= 1.5 and ratio >= 1.2
        print(f"{code}-{lv:5s} vs {','.join(nb):6s} peak {math.hypot(*shift):5.1f} m  ratio {ratio:4.2f}  "
              f"{'confirmed' if ok else 'not confirmed'}")


if __name__ == "__main__":
    main(sys.argv[1:])
