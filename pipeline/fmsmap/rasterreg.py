"""Translation-only registration of one floor onto already placed floors.

Rasterises room areas and room boundaries (walls) and finds the global optimum by
FFT cross-correlation. Walls line up vertically in real buildings, so the wall term
pins down partial floors (mezzanines, penthouses) that could slide inside a larger one.
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw
from scipy.signal import fftconvolve

RES = 0.4  # metres per pixel


def _raster(rings, origin, size, fill):
    img = Image.new("L", size, 0)
    d = ImageDraw.Draw(img)
    for r in rings:
        pts = [((x - origin[0]) / RES, (y - origin[1]) / RES) for x, y in r]
        if len(pts) < 3:
            continue
        if fill:
            d.polygon(pts, fill=1)
        else:
            d.line(pts + [pts[0]], fill=1, width=1)
    return np.asarray(img, dtype=np.float32)


def _dilate(a):
    b = a.copy()
    b[1:] = np.maximum(b[1:], a[:-1]); b[:-1] = np.maximum(b[:-1], a[1:])
    c = b.copy()
    c[:, 1:] = np.maximum(c[:, 1:], b[:, :-1]); c[:, :-1] = np.maximum(c[:, :-1], b[:, 1:])
    return c


def register(move_rings, ref_rings, extra_area_rings=()):
    """Best shift (dx, dy) of move_rings onto ref_rings; rings are in one metric frame.

    Returns {"shift", "score", "area", "wall", "score0", "area0", "wall0"} where the
    0-suffixed values are the scores without any shift.
    """
    def bounds(rs):
        a = np.vstack([np.asarray(r, float) for r in rs])
        return a.min(0), a.max(0)

    (mlo, mhi), (rlo, rhi) = bounds(move_rings), bounds(list(ref_rings) + list(extra_area_rings))
    msize = (int((mhi[0] - mlo[0]) / RES) + 3, int((mhi[1] - mlo[1]) / RES) + 3)
    rsize = (int((rhi[0] - rlo[0]) / RES) + 3, int((rhi[1] - rlo[1]) / RES) + 3)
    ma, mw = _raster(move_rings, mlo, msize, True), _raster(move_rings, mlo, msize, False)
    ra = _raster(list(ref_rings) + list(extra_area_rings), rlo, rsize, True)
    rw = _dilate(_raster(ref_rings, rlo, rsize, False))
    na, nw = max(ma.sum(), 1.0), max(mw.sum(), 1.0)
    ca = fftconvolve(ra, ma[::-1, ::-1], mode="full") / na
    cw = fftconvolve(rw, mw[::-1, ::-1], mode="full") / nw
    total = ca + cw
    iy, ix = np.unravel_index(np.argmax(total), total.shape)
    # index (iy, ix) <-> shift of move raster origin relative to ref raster origin
    oy, ox = iy - (ma.shape[0] - 1), ix - (ma.shape[1] - 1)
    dx = rlo[0] + ox * RES - mlo[0]
    dy = rlo[1] + oy * RES - mlo[1]
    # zero-shift index
    zx = int(round((mlo[0] - rlo[0]) / RES)) + (ma.shape[1] - 1)
    zy = int(round((mlo[1] - rlo[1]) / RES)) + (ma.shape[0] - 1)
    inside = 0 <= zy < total.shape[0] and 0 <= zx < total.shape[1]
    a0 = float(ca[zy, zx]) if inside else 0.0
    w0 = float(cw[zy, zx]) if inside else 0.0
    return {"shift": (float(dx), float(dy)), "score": float(total[iy, ix]), "area": float(ca[iy, ix]),
            "wall": float(cw[iy, ix]), "score0": a0 + w0, "area0": a0, "wall0": w0}
