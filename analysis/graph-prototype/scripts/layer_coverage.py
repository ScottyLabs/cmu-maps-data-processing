"""Per-floor layer availability across the Nov 6 capture, from manifest.json object keys.

usage (dataflow environment): uv run python -I layer_coverage.py <cache_dir>
Result on 2026-11-14: 484 floor dirs; doors 24%, walls 25%, room polygons 99%, room numbers 95%.
"""

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from clients._s3_client import get_s3_client_singleton as g

out = Path(sys.argv[1])
cache = out / "capture-manifest.json"
if cache.exists():
    m = json.loads(cache.read_text())
else:
    c = g()
    m = json.loads(c.client.get_object(c.bucket_name, "captures/fms-20261106/manifest.json").read())
    cache.write_text(json.dumps(m))

floors = defaultdict(set)  # (building, level) -> set of layer names
for o in m["objects"]:
    mm = re.match(r"captures/fms-20261106/[^/]+/raw/fms/(FMS-[^/]+)/([^/]+)/(.+)$", o["key"])
    if not mm:
        continue
    b, lvl, fname = mm.groups()
    if fname == "default.svg":
        floors[(b, lvl)].add("__default__")
    elif fname.startswith("layer-") and fname.endswith(".svg"):
        floors[(b, lvl)].add(fname[6:-4].replace("ARCH%7C", "").replace("%7C", "|"))

cats = {
    "door": r"A-DOOR",
    "wall": r"A-WALL",
    "room boundary": r"^A-SPAC-(INTR|EXTR)$|A-SPAC-EXTR",
    "room number": r"A-SPAC-IDEN-RMNO",
    "stairs": r"A-FLOR-STRS",
    "elevator": r"A-FLOR-EVTR",
    "glazing": r"A-GLAZ",
}
total = len(floors)
have = Counter()
missing_doors = []
missing_walls = []
nlayers = []
for (b, lvl), layers in floors.items():
    nlayers.append(len(layers))
    for cat, pat in cats.items():
        if any(re.search(pat, L) for L in layers):
            have[cat] += 1
    if not any(re.search(cats["door"], L) for L in layers):
        missing_doors.append((b, lvl, len(layers)))
    if not any(re.search(cats["wall"], L) for L in layers):
        missing_walls.append((b, lvl, len(layers)))

print(f"floors with a default.svg: {sum('__default__' in L for L in floors.values())} of {total} floor dirs")
print(f"layers per floor: min {min(nlayers)} median {sorted(nlayers)[len(nlayers)//2]} max {max(nlayers)}")
for cat in cats:
    print(f"  {cat:14} {have[cat]:4} / {total}  ({have[cat]/total:.0%})")
print(f"\nfloors WITHOUT a door layer: {len(missing_doors)}")
by_b = Counter(b for b, _, _ in missing_doors)
print("  by building (count of floors):", dict(by_b.most_common(20)))
print(f"floors WITHOUT a wall layer: {len(missing_walls)}")
alt = Counter()
for b, lvl, _ in missing_doors:
    for L in floors[(b, lvl)]:
        alt[L] += 1
print("  most common layers on door-less floors:", alt.most_common(15))
variants = Counter()
for layers in floors.values():
    for L in layers:
        if re.search(r"A-DOOR", L):
            variants[L] += 1
print("\ndoor layer name variants:", dict(variants))
