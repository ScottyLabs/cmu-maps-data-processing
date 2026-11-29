"""Vertical penetrations that FMS leaves out of its room inventory.

FMS space polygons cover assignable and circulation area; stair wells and elevator
shafts are frequently just gaps inside the gross floor outline (A-SPAC-EXTR).
A gap is the gross outline minus all spaces, opened to remove wall slivers.
"""
from __future__ import annotations

from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize, unary_union

from . import shapes


def gross_outline(floor):
    lines = [LineString(l) for l in floor.get("exterior", []) if len(l) >= 2]
    polys = [p for p in polygonize(unary_union(lines))] if lines else []
    closed = [Polygon(l) for l in floor.get("exterior", []) if len(l) >= 4 and l[0] == l[-1]]
    polys += [p.buffer(0) for p in closed if p.is_valid or True]
    polys = [p for p in polys if not p.is_empty and p.area > 5]
    if not polys:
        return shapes.floor_shape(floor, close=1.5)
    return unary_union(polys).buffer(0)


def floor_voids(floor, lo=2.5, hi=90.0):
    """Gaps (CAD frame polygons) between the gross outline and the room polygons."""
    polys = [p for p in shapes.space_polys(floor) if not p.is_empty]
    if not polys:
        return []
    gross = gross_outline(floor)
    free = gross.difference(unary_union([p.buffer(0.3, join_style=2) for p in polys]))
    free = free.buffer(-0.45, join_style=2).buffer(0.45 + 0.3, join_style=2).intersection(gross)
    out = []
    for g in getattr(free, "geoms", [free]):
        if g.geom_type == "Polygon" and lo <= g.area <= hi:
            mrr = g.minimum_rotated_rectangle
            fill = g.area / max(mrr.area, 1e-6)
            if fill > 0.55:           # compact, not a wall remnant
                out.append(g.simplify(0.1))
    return out
