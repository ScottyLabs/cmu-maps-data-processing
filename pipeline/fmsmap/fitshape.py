"""Rigid registration of a floor outline onto a geographic building footprint."""
from __future__ import annotations

import math

import numpy as np
from scipy.optimize import minimize

from . import geo
from .shapes import transform_geom


def iou(a, b):
    if a.is_empty or b.is_empty:
        return 0.0
    i = a.intersection(b).area
    return i / (a.area + b.area - i)


def containment(a, b):
    """Fraction of a inside b."""
    return a.intersection(b).area / a.area if a.area else 0.0


def fit_footprint(shape, target, score=iou, step=3.0, keep=6):
    """Search rotation x translation maximising score(T(shape), target).

    Returns candidates sorted by score: [(score, Rigid)], distinct in rotation.
    """
    shape = shape.simplify(0.4)
    target = target.simplify(0.3)
    sc, tc = shape.centroid, target.centroid
    # Coarse: rotate about centroid, align centroids / bbox centres.
    coarse = []
    for th in np.arange(0, 360, step):
        base = geo.Rigid(th)
        cx, cy = base.apply(sc.x, sc.y)
        rot = transform_geom(shape, base)
        rb, tb = rot.bounds, target.bounds
        offs = {(tc.x - cx, tc.y - cy),
                ((tb[0] + tb[2]) / 2 - (rb[0] + rb[2]) / 2, (tb[1] + tb[3]) / 2 - (rb[1] + rb[3]) / 2)}
        best = max(((score(transform_geom(shape, geo.Rigid(th, ox, oy)), target), ox, oy) for ox, oy in offs))
        coarse.append((best[0], th, best[1], best[2]))
    coarse.sort(reverse=True)

    def refine(th, tx, ty):
        def cost(p):
            return -score(transform_geom(shape, geo.Rigid(p[0], p[1], p[2])), target)
        res = minimize(cost, [th, tx, ty], method="Nelder-Mead",
                       options={"xatol": 0.02, "fatol": 1e-5, "maxiter": 400,
                                "initial_simplex": [[th, tx, ty], [th + 2, tx, ty], [th, tx + 2, ty], [th, tx, ty + 2]]})
        return -res.fun, geo.Rigid(res.x[0] % 360, res.x[1], res.x[2])

    out = []
    for s, th, tx, ty in coarse[: keep * 3]:
        if any(abs((th - o[1].theta + 180) % 360 - 180) < 12 for o in out):
            continue
        out.append(refine(th, tx, ty))
        out = _dedupe(out)
        if len(out) >= keep:
            break
    out.sort(key=lambda x: -x[0])
    return out


def _dedupe(cands):
    cands = sorted(cands, key=lambda x: -x[0])
    out = []
    for s, t in cands:
        if not any(abs((t.theta - o[1].theta + 180) % 360 - 180) < 8 and math.hypot(t.tx - o[1].tx, t.ty - o[1].ty) < 50 for o in out):
            out.append((s, t))
    return out


def chamfer(a, b, step=1.0, cap=6.0):
    """Symmetric mean distance (m) between two outlines, capped per sample."""
    def pts(g):
        out = []
        for poly in getattr(g, "geoms", [g]):
            if poly.is_empty:
                continue
            ln = poly.exterior
            out += [ln.interpolate(d) for d in np.arange(0, ln.length, step)]
        return out
    if a.is_empty or b.is_empty:
        return cap
    da = np.array([b.boundary.distance(p) for p in pts(a)])
    db = np.array([a.boundary.distance(p) for p in pts(b)])
    return float((np.minimum(da, cap).mean() + np.minimum(db, cap).mean()) / 2)
