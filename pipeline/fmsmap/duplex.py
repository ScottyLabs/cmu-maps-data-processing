"""Split a footprint shared by two FMS buildings (duplexes) using their address points.

The footprint is cut by a straight line perpendicular to one of its principal axes, at
the position that divides its area in proportion to the two houses' floor areas. A cut
is accepted only if each part holds its own house's address point and not the
other's. Each house is then registered onto its own part instead of the whole outline.
"""
from __future__ import annotations

import math

from shapely import affinity
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import split


def _axis_angles(fp):
    mrr = fp.minimum_rotated_rectangle
    x, y = mrr.exterior.coords.xy
    a = math.degrees(math.atan2(y[1] - y[0], x[1] - x[0]))
    return [a, a + 90]


def _cut(fp, angle, frac):
    """Part of fp on the low side of a line at `angle` holding `frac` of the area."""
    c = fp.centroid
    r = affinity.rotate(fp, -angle, origin=c)
    x0, y0, x1, y1 = r.bounds
    lo, hi = x0, x1
    for _ in range(40):
        mid = (lo + hi) / 2
        left = r.intersection(Polygon([(x0 - 1, y0 - 1), (mid, y0 - 1), (mid, y1 + 1), (x0 - 1, y1 + 1)]))
        if left.area / r.area < frac:
            lo = mid
        else:
            hi = mid
    left = r.intersection(Polygon([(x0 - 1, y0 - 1), (mid, y0 - 1), (mid, y1 + 1), (x0 - 1, y1 + 1)]))
    right = r.difference(left)
    return affinity.rotate(left, angle, origin=c), affinity.rotate(right, angle, origin=c)


def halves(fp, area_a, area_b, pt_a, pt_b):
    """(part for a, part for b) or None when no straight cut separates the address points."""
    frac = area_a / (area_a + area_b)
    found = []
    for ang in _axis_angles(fp):
        for flip in (False, True):
            f = 1 - frac if flip else frac
            p1, p2 = _cut(fp, ang, f)
            pa, pb = (p2, p1) if flip else (p1, p2)
            if pa.buffer(0.5).contains(Point(pt_a)) and pb.buffer(0.5).contains(Point(pt_b)) \
                    and not pa.contains(Point(pt_b)) and not pb.contains(Point(pt_a)):
                found.append((pa, pb))
    if len(found) != 1:
        return None
    return found[0]
