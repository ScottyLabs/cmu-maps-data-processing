"""Local tangent-plane projection and rigid/similarity transforms."""
from __future__ import annotations

import math

import numpy as np

LAT0, LON0 = 40.4433, -79.9436  # campus origin for the local east/north frame
# Metres per degree, identical to @cmumaps/common (coordinates.ts) so that placements
# evaluated by the application reproduce the exported coordinates exactly.
LATITUDE_RATIO = 111318.8450631976
LONGITUDE_RATIO = 84719.3945182816


def to_local(lat, lon, origin=(LAT0, LON0)):
    return ((lon - origin[1]) * LONGITUDE_RATIO, (lat - origin[0]) * LATITUDE_RATIO)


def to_geo(x, y, origin=(LAT0, LON0)):
    return (origin[0] + y / LATITUDE_RATIO, origin[1] + x / LONGITUDE_RATIO)


class Rigid:
    """p' = s * R(theta) p + t  (theta in degrees, counter-clockwise)."""

    def __init__(self, theta=0.0, tx=0.0, ty=0.0, s=1.0):
        self.theta, self.tx, self.ty, self.s = theta, tx, ty, s
        r = math.radians(theta)
        self.c, self.sn = math.cos(r) * s, math.sin(r) * s

    def apply(self, x, y):
        return (self.c * x - self.sn * y + self.tx, self.sn * x + self.c * y + self.ty)

    def apply_array(self, a):
        a = np.asarray(a, dtype=float)
        m = np.array([[self.c, -self.sn], [self.sn, self.c]])
        return a @ m.T + np.array([self.tx, self.ty])

    def compose(self, inner: "Rigid") -> "Rigid":
        """self ∘ inner."""
        tx, ty = self.apply(inner.tx, inner.ty)
        return Rigid(self.theta + inner.theta, tx, ty, self.s * inner.s)

    def inverse(self) -> "Rigid":
        inv = Rigid(-self.theta, 0, 0, 1 / self.s)
        tx, ty = inv.apply(-self.tx, -self.ty)
        return Rigid(-self.theta, tx, ty, 1 / self.s)

    def to_dict(self):
        return {"theta": round(self.theta % 360, 5), "tx": round(self.tx, 4), "ty": round(self.ty, 4),
                "s": round(self.s, 6)}

    @classmethod
    def from_dict(cls, d):
        return cls(d["theta"], d["tx"], d["ty"], d.get("s", 1.0))


def fit_rigid(src, dst, scale=False) -> Rigid:
    """Least-squares rotation+translation (optionally scale) mapping src -> dst."""
    src, dst = np.asarray(src, float), np.asarray(dst, float)
    cs, cd = src.mean(0), dst.mean(0)
    a, b = src - cs, dst - cd
    num = (a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]).sum()
    den = (a[:, 0] * b[:, 0] + a[:, 1] * b[:, 1]).sum()
    theta = math.degrees(math.atan2(num, den))
    s = 1.0
    if scale:
        s = math.hypot(num, den) / max((a**2).sum(), 1e-12)
    t = Rigid(theta, 0, 0, s)
    tx, ty = cd - np.array(t.apply(*cs))
    return Rigid(theta, tx, ty, s)


def ransac_rigid(src, dst, tol=2.0, iters=600, seed=7, scale=False):
    """Robust rigid fit from putative point pairs. Returns (Rigid, inlier mask)."""
    src, dst = np.asarray(src, float), np.asarray(dst, float)
    n = len(src)
    if n < 2:
        return None, np.zeros(n, bool)
    rng = np.random.default_rng(seed)
    best, best_in = None, np.zeros(n, bool)
    for _ in range(iters):
        i, j = rng.choice(n, 2, replace=False)
        d1, d2 = np.linalg.norm(src[i] - src[j]), np.linalg.norm(dst[i] - dst[j])
        if d1 < 3 or (not scale and abs(d1 - d2) > 2 * tol):
            continue
        t = fit_rigid(src[[i, j]], dst[[i, j]], scale)
        res = np.linalg.norm(t.apply_array(src) - dst, axis=1)
        mask = res < tol
        if mask.sum() > best_in.sum():
            best, best_in = t, mask
    if best is None or best_in.sum() < 2:
        return None, best_in
    for _ in range(3):
        best = fit_rigid(src[best_in], dst[best_in], scale)
        res = np.linalg.norm(best.apply_array(src) - dst, axis=1)
        best_in = res < tol
        if best_in.sum() < 2:
            break
    return best, best_in
