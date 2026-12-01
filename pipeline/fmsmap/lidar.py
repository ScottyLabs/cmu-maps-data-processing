"""Airborne lidar around a building, from the USGS 3DEP point clouds (Entwine Point Tiles).

The 2019 Western Pennsylvania collection (PA_WesternPA_*_2019, QL2) covers Pittsburgh and
is public in the `usgs-lidar-public` bucket as an EPT octree: every node of the octree is a
LAZ file, and the union of all nodes that intersect a box is the full-resolution cloud in
that box. `points(box)` reads exactly those nodes.

`grids(box)` turns the points into two rasters in the pipeline's local metric frame
(geo.to_local): ground elevation (class 2, interpolated) and height above ground of the
highest return (the roof). Results are cached in BUILD/lidar/ so tools can rerun offline.

This is a review tool: it needs network access to s3-us-west-2.amazonaws.com and is not
part of a normal pipeline run (decisions it supports are recorded in
config/georef_overrides.json).
"""
from __future__ import annotations

import io
import json
import math
import urllib.request
from functools import lru_cache

import numpy as np

from . import geo
from .common import BUILD

BUCKET = "https://s3-us-west-2.amazonaws.com/usgs-lidar-public"
DATASETS = ("PA_WesternPA_1_2019", "PA_WesternPA_2_2019")
RES = 0.5          # raster cell (m)
CACHE = BUILD / "lidar"


def _get(url, tries=4):
    last = None
    for k in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                return r.read()
        except Exception as e:      # network hiccups: retry with backoff
            last = e
            import time
            time.sleep(2 ** k)
    raise last


@lru_cache(maxsize=None)
def _meta(ds):
    return json.loads(_get(f"{BUCKET}/{ds}/ept.json"))


@lru_cache(maxsize=None)
def _hier(ds, key):
    return json.loads(_get(f"{BUCKET}/{ds}/ept-hierarchy/{key}.json"))


def _merc(lat, lon):
    from pyproj import Transformer
    t = Transformer.from_crs(4326, 3857, always_xy=True)
    return t.transform(lon, lat)


def _nodes(ds, box3857):
    """Keys of all octree nodes intersecting the box (x0, y0, x1, y1) that hold points."""
    b = _meta(ds)["bounds"]
    x0, y0, x1, y1 = box3857
    out, stack = [], [("0-0-0-0", "0-0-0-0")]     # (node, hierarchy file it is listed in)
    while stack:
        key, hfile = stack.pop()
        d, X, Y, Z = map(int, key.split("-"))
        size = (b[3] - b[0]) / 2 ** d
        nx0, ny0 = b[0] + X * size, b[1] + Y * size
        if nx0 > x1 or nx0 + size < x0 or ny0 > y1 or ny0 + size < y0:
            continue
        h = _hier(ds, hfile)
        n = h.get(key)
        if n is None:
            continue
        if n == -1:                       # the subtree is listed in its own file
            hfile = key
            n = _hier(ds, hfile).get(key, 0)
        if n > 0:
            out.append(key)
        for dx in (0, 1):
            for dy in (0, 1):
                for dz in (0, 1):
                    stack.append((f"{d + 1}-{2 * X + dx}-{2 * Y + dy}-{2 * Z + dz}", hfile))
    return out


def points(lat0, lon0, lat1, lon1):
    """Points in the lat/lon box: array of (x_local, y_local, z, classification, return no., returns)."""
    import laspy
    from pyproj import Transformer
    mx0, my0 = _merc(lat0, lon0)
    mx1, my1 = _merc(lat1, lon1)
    box = (min(mx0, mx1), min(my0, my1), max(mx0, mx1), max(my0, my1))
    back = Transformer.from_crs(3857, 4326, always_xy=True)
    parts = []
    for ds in DATASETS:
        b = _meta(ds)["bounds"]
        if box[0] > b[3] or box[2] < b[0] or box[1] > b[4] or box[3] < b[1]:
            continue
        for key in sorted(_nodes(ds, box)):
            las = laspy.read(io.BytesIO(_get(f"{BUCKET}/{ds}/ept-data/{key}.laz")))
            x, y = np.asarray(las.x), np.asarray(las.y)
            m = (x >= box[0]) & (x <= box[2]) & (y >= box[1]) & (y <= box[3])
            if not m.any():
                continue
            lon, lat = back.transform(x[m], y[m])
            lx, ly = geo.to_local(np.asarray(lat), np.asarray(lon))
            parts.append(np.column_stack([lx, ly, np.asarray(las.z)[m],
                                          np.asarray(las.classification)[m],
                                          np.asarray(las.return_number)[m],
                                          np.asarray(las.number_of_returns)[m]]))
        if parts:
            break                          # the first collection covering the box is enough
    return np.vstack(parts) if parts else np.zeros((0, 6))


def grids(name, x0, y0, x1, y1, pad=25.0):
    """Ground elevation and roof height above ground on a RES grid over the local box
    (x0, y0, x1, y1) grown by pad. Cached as BUILD/lidar/<name>.npz.
    Returns dict(origin=(gx0, gy0), res, ground, height, count)."""
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / f"{name}.npz"
    if f.exists() and "single" in np.load(f).files:
        z = np.load(f)
        return {k: z[k] for k in z.files} | {"origin": tuple(z["origin"]), "res": float(z["res"])}
    gx0, gy0, gx1, gy1 = x0 - pad, y0 - pad, x1 + pad, y1 + pad
    lat0, lon0 = geo.to_geo(gx0, gy0)
    lat1, lon1 = geo.to_geo(gx1, gy1)
    p = points(lat0, lon0, lat1, lon1)
    W, H = int(math.ceil((gx1 - gx0) / RES)), int(math.ceil((gy1 - gy0) / RES))
    ground = np.full((H, W), np.nan)
    top = np.full((H, W), np.nan)
    count = np.zeros((H, W), int)
    nground = np.zeros((H, W), int)
    nsingle = np.zeros((H, W), int)
    if len(p):
        c = ((p[:, 0] - gx0) / RES).astype(int)
        r = ((p[:, 1] - gy0) / RES).astype(int)
        ok = (c >= 0) & (c < W) & (r >= 0) & (r < H)
        p, r, c = p[ok], r[ok], c[ok]
        keep = (p[:, 3] != 7) & (p[:, 3] != 18)          # drop noise
        p, r, c = p[keep], r[keep], c[keep]
        np.add.at(count, (r, c), 1)
        ng = p[:, 3] != 2                                 # not ground
        single = ng & (p[:, 5] == 1)                      # one return: hard surface, not foliage
        np.add.at(nground, (r[ng], c[ng]), 1)
        np.add.at(nsingle, (r[single], c[single]), 1)
        top_flat = np.full(H * W, -np.inf)
        np.maximum.at(top_flat, r * W + c, p[:, 2])
        top = np.where(np.isfinite(top_flat), top_flat, np.nan).reshape(H, W)
        g = p[:, 3] == 2
        if g.any():
            gs = np.zeros(H * W); gn = np.zeros(H * W)
            np.add.at(gs, r[g] * W + c[g], p[g, 2]); np.add.at(gn, r[g] * W + c[g], 1)
            ground = np.where(gn > 0, gs / np.maximum(gn, 1), np.nan).reshape(H, W)
    ground_f = _fill(ground)
    top_f = _fill(top)
    height = top_f - ground_f
    out = {"origin": np.array([gx0, gy0]), "res": np.array(RES), "ground": ground_f, "height": height,
           "top": top_f, "ground_raw": ground, "count": count, "nonground": nground,
           "single": nsingle}
    np.savez_compressed(f, **out)
    return out | {"origin": (gx0, gy0), "res": RES}


def roof_mask(gr, min_height=2.5, min_single=0.7):
    """Cells that are roof: raised above the ground and mostly single returns (not trees)."""
    from scipy import ndimage
    ng = gr["nonground"]
    sf = np.where(ng > 0, gr["single"] / np.maximum(ng, 1), 0)
    m = (gr["height"] > min_height) & (sf >= min_single) & (ng > 0)
    m = ndimage.binary_closing(m, np.ones((3, 3)), iterations=2)
    return ndimage.binary_opening(m, np.ones((3, 3)))


def _fill(a):
    """Fill empty cells from the nearest filled cell."""
    from scipy import ndimage
    m = np.isnan(a)
    if m.all():
        return a
    idx = ndimage.distance_transform_edt(m, return_distances=False, return_indices=True)
    return a[tuple(idx)]


def sample(gr, key, xs, ys):
    """Values of a grid at local points (nearest cell)."""
    gx0, gy0 = gr["origin"]
    a = gr[key]
    c = np.clip(((np.asarray(xs) - gx0) / gr["res"]).astype(int), 0, a.shape[1] - 1)
    r = np.clip(((np.asarray(ys) - gy0) / gr["res"]).astype(int), 0, a.shape[0] - 1)
    return a[r, c]
