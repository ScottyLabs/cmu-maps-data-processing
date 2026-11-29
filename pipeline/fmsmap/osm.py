"""Read OpenStreetMap XML extracts: building footprints and entrance nodes."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from lxml import etree
from shapely.geometry import Polygon
from shapely.ops import unary_union

from . import geo
from .common import BUILD

OSM_DIR = Path(os.environ.get("FMS_OSM", BUILD / "osm"))


@lru_cache(maxsize=1)
def load():
    """Merge every *.osm file: returns (nodes, ways, relations)."""
    nodes, ways, rels = {}, {}, {}
    for p in sorted(OSM_DIR.glob("*.osm")):
        root = etree.parse(str(p)).getroot()
        for el in root:
            tags = {t.get("k"): t.get("v") for t in el.findall("tag")}
            if el.tag == "node":
                nodes[el.get("id")] = (float(el.get("lat")), float(el.get("lon")), tags)
            elif el.tag == "way":
                w = ways.setdefault(el.get("id"), {"nds": [n.get("ref") for n in el.findall("nd")], "tags": tags})
                if not w["tags"]:
                    w["tags"] = tags
            elif el.tag == "relation":
                rels[el.get("id")] = {"members": [(m.get("type"), m.get("ref"), m.get("role")) for m in el.findall("member")],
                                      "tags": tags}
    return nodes, ways, rels


def _ring(way, nodes):
    pts = [nodes[n] for n in way["nds"] if n in nodes]
    if len(pts) < 4 or len(pts) != len(way["nds"]):
        return None
    return Polygon([geo.to_local(lat, lon) for lat, lon, _ in pts]).buffer(0)


@lru_cache(maxsize=1)
def buildings():
    """[{id, tags, poly (local frame), entrances [(xy, tags)]}] for complete building outlines."""
    nodes, ways, rels = load()
    out = []
    in_rel = set()
    for rid, r in rels.items():
        if "building" not in r["tags"] and r["tags"].get("type") != "building":
            continue
        outers = [ways[ref] for t, ref, role in r["members"] if t == "way" and role in ("outer", "") and ref in ways]
        inners = [ways[ref] for t, ref, role in r["members"] if t == "way" and role == "inner" and ref in ways]
        polys = [p for p in (_ring(w, nodes) for w in outers) if p is not None and not p.is_empty]
        if not polys:
            continue
        g = unary_union(polys)
        for w in inners:
            h = _ring(w, nodes)
            if h is not None:
                g = g.difference(h)
        in_rel.update(ref for t, ref, role in r["members"] if t == "way")
        out.append({"id": f"relation/{rid}", "tags": r["tags"], "poly": g,
                    "nds": [n for w in outers for n in w["nds"]]})
    for wid, w in ways.items():
        if "building" not in w["tags"] or wid in in_rel:
            continue
        p = _ring(w, nodes)
        if p is None or p.is_empty:
            continue
        out.append({"id": f"way/{wid}", "tags": w["tags"], "poly": p, "nds": w["nds"]})
    for b in out:
        b["entrances"] = [(geo.to_local(nodes[n][0], nodes[n][1]), nodes[n][2])
                          for n in dict.fromkeys(b["nds"]) if n in nodes and "entrance" in nodes[n][2]]
    return out
