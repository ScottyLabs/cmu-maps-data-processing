"""Floor loading and footprint-shape helpers shared by georeferencing stages."""
from __future__ import annotations

from functools import lru_cache

import numpy as np
from shapely import affinity
from shapely.geometry import MultiPolygon, Polygon
from shapely.ops import unary_union

from . import geo
from .common import BUILD, SOURCE, floor_sort_key, read_json

CORE_TYPES = {"Elevator": "E", "Stairs": "S"}


def load_floors(fms_id):
    d = BUILD / "joined" / fms_id
    out = {}
    for p in d.glob("*.json"):
        f = read_json(p)
        out[f["level"]] = f
    return dict(sorted(out.items(), key=lambda kv: floor_sort_key(kv[0])))


def space_polys(floor):
    out = []
    for s in floor["spaces"]:
        p = Polygon(s["ring"], s["holes"])
        if not p.is_valid:
            p = p.buffer(0)
        out.append(p)
    return out


def floor_shape(floor, close=0.6):
    """Outline of a floor: union of its spaces with wall gaps closed."""
    polys = [p for p in space_polys(floor) if not p.is_empty]
    if not polys:
        return Polygon()
    u = unary_union([p.buffer(close, join_style=2) for p in polys]).buffer(-close * 0.6, join_style=2)
    return u.simplify(0.25)


def cores(floor):
    """Vertical circulation spaces: (kind, centroid xy, area, polygon)."""
    out = []
    for s, p in zip(floor["spaces"], space_polys(floor)):
        k = CORE_TYPES.get(s["type"])
        if k and not p.is_empty:
            c = p.centroid
            out.append((k, (c.x, c.y), p.area, p))
    return out


def transform_geom(g, t: geo.Rigid):
    return affinity.affine_transform(g, [t.c, -t.sn, t.sn, t.c, t.tx, t.ty])


def largest(g):
    if isinstance(g, MultiPolygon):
        return max(g.geoms, key=lambda x: x.area)
    return g


@lru_cache(maxsize=1)
def old_buildings():
    return read_json(SOURCE / "datasets" / "old" / "floorplans" / "buildings.json")


@lru_cache(maxsize=1)
def old_floorplans():
    return read_json(SOURCE / "datasets" / "old" / "floorplans" / "floorplans.json")


def ring_local(ring):
    return [geo.to_local(c["latitude"], c["longitude"]) for c in ring]


@lru_cache(maxsize=1)
def osm_buildings():
    """Application buildings whose control comes from config/osm_footprints.json.

    Returns {code: {"fms_id", "name", "osm", "shapes", "entrances", "tags"}}.
    """
    from .common import CONFIG
    cw = read_json(CONFIG / "buildings.json")["buildings"]
    p = CONFIG / "osm_footprints.json"
    els = read_json(p)["elements"] if p.exists() else {}
    out = {}
    for e in cw:
        if e.get("control") != "osm":
            continue
        rings = [els[i]["outline"] for i in e["osm"]]
        out[e["codes"][0]] = {"fms_id": e["fms_id"], "name": e.get("fms_name") or e["codes"][0], "osm": e["osm"],
                              "shapes": rings, "entrances": [n for i in e["osm"] for n in els[i]["entrances"]],
                              "tags": [els[i]["tags"] for i in e["osm"]]}
    return out


def footprint(code):
    """Building footprint in the local frame (historical buildings.json, else OSM extract)."""
    b = osm_buildings().get(code) or old_buildings()[code]   # a configured OSM outline overrides the historical one
    polys = [Polygon(ring_local(r)).buffer(0) for r in b["shapes"]]
    return unary_union(polys)
