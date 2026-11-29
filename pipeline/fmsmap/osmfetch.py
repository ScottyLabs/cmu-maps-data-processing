"""Download the OpenStreetMap extracts used for building control and keep only what is needed.

Writes config/osm_footprints.json: for every OSM element named in config/buildings.json
its tags, outline (lat/lon) and entrance nodes. The full extracts stay in BUILD/osm.
Data (c) OpenStreetMap contributors, ODbL 1.0.
"""
from __future__ import annotations

import time
import urllib.request

from lxml import etree

from . import osm
from .common import CONFIG, read_json, write_json

API = "https://api.openstreetmap.org/api/0.6/map?bbox={}"
TILES = {
    # main campus, Craig/Henry/Fifth, Morewood: 3 x 3 tiles
    **{f"campus-{i}{j}": (lon, lat, round(lon + 0.009, 4), round(lat + 0.0075, 4))
       for i, lat in enumerate((40.4330, 40.4405, 40.4480)) for j, lon in enumerate((-79.9600, -79.9510, -79.9420))},
    "nrec": (-79.9664, 40.4672, -79.9560, 40.4752),
    "penn": (-79.9190, 40.4522, -79.9060, 40.4622),
    "hazelwood": (-79.9558, 40.4060, -79.9402, 40.4180),
    "etna": (-79.9535, 40.4910, -79.9405, 40.5010),
    "ppg": (-80.0061, 40.4376, -80.0009, 40.4416),
    "pine88": (-74.0099, 40.7048, -74.0059, 40.7078),
    "melwood": (-79.9570, 40.4535, -79.9505, 40.4584),
    "murray": (-79.9260, 40.4348, -79.9195, 40.4397),
    "ptc": (-79.9681, 40.4302, -79.9616, 40.4352),
}


def fetch():
    osm.OSM_DIR.mkdir(parents=True, exist_ok=True)
    for name, b in TILES.items():
        out = osm.OSM_DIR / f"{name}.osm"
        if out.exists():
            continue
        for attempt in range(4):
            try:
                with urllib.request.urlopen(API.format(",".join(map(str, b))), timeout=180) as r:
                    data = r.read()
                etree.fromstring(data)
                out.write_bytes(data)
                print("fetched", name, len(data))
                break
            except Exception as exc:  # network hiccup: back off and retry
                print("retry", name, exc)
                time.sleep(5 * (attempt + 1))


def extract():
    nodes, ways, rels = osm.load()
    by = {b["id"]: b for b in osm.buildings()}
    want = [i for e in read_json(CONFIG / "buildings.json")["buildings"] for i in e.get("osm", [])]
    out = {}
    for i in want:
        kind, ref = i.split("/")
        el = ways[ref] if kind == "way" else None
        if el is None:
            raise SystemExit(f"{i} not in extract")
        ring = [{"latitude": nodes[n][0], "longitude": nodes[n][1]} for n in el["nds"]]
        ents = [{"id": n, "latitude": nodes[n][0], "longitude": nodes[n][1], "entrance": nodes[n][2].get("entrance")}
                for n in dict.fromkeys(el["nds"]) if "entrance" in nodes[n][2]]
        out[i] = {"tags": el["tags"], "outline": ring, "entrances": ents, "area_m2": round(by[i]["poly"].area, 1)}
    # walkways and entrances within 30 m of any building footprint, for doorcheck
    from shapely.geometry import LineString, Point
    from shapely.ops import unary_union

    from . import geo, shapes
    from shapely.geometry import Polygon
    zone = unary_union([Polygon(shapes.ring_local(r)).buffer(0) for b in shapes.old_buildings().values() for r in b["shapes"]]
                       + [osm_poly for osm_poly in (by[i]["poly"] for i in want)]).buffer(30)
    ped = {"footway", "path", "steps", "pedestrian", "service", "cycleway", "living_street", "corridor"}
    walk = []
    for w in ways.values():
        if w["tags"].get("highway") in ped and all(n in nodes for n in w["nds"]):
            ll = [(round(nodes[n][0], 7), round(nodes[n][1], 7)) for n in w["nds"]]
            if len(ll) >= 2 and LineString([geo.to_local(a, b) for a, b in ll]).intersects(zone):
                walk.append(ll)
    ents = sorted({(round(la, 7), round(lo, 7)) for la, lo, t in nodes.values()
                   if "entrance" in t and t.get("entrance") != "emergency" and zone.contains(Point(geo.to_local(la, lo)))})
    write_json(CONFIG / "osm_walkways.json", {
        "_comment": "Pedestrian ways and entrance nodes near buildings, (c) OpenStreetMap contributors, ODbL 1.0.",
        "ways": sorted(walk), "entrances": [list(e) for e in ents]}, compact=True)
    print("walkways", len(walk), "entrances", len(ents))
    write_json(CONFIG / "osm_footprints.json", {
        "_comment": "Building outlines from OpenStreetMap, (c) OpenStreetMap contributors, ODbL 1.0. Regenerate with python -m fmsmap.osmfetch.",
        "elements": out})
    print("footprints", len(out))


if __name__ == "__main__":
    fetch()
    extract()
