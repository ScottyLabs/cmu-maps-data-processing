"""Download one building's capture from the Nov 6 snapshot into a local folder.

usage (inside the maps repo's dataflow environment, which has the S3 client):
  cd apps/dataflow && uv run python -I fetch_capture.py main-fms-195 <out_dir>
"""

import json
import sys
from pathlib import Path

from clients._s3_client import get_s3_client_singleton as g

building = sys.argv[1]  # e.g. main-fms-016
out = Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
prefix = f"captures/fms-20261106/fms-20261106-{building}/"
c = g()
objs = list(c.client.list_objects(c.bucket_name, prefix=prefix, recursive=True))
for o in objs:
    rel = o.object_name[len(prefix):]
    dest = out / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        dest.write_bytes(c.client.get_object(c.bucket_name, o.object_name).read())
cap = json.loads((out / "capture.json").read_text())
print("site", cap["selection"]["site"], "buildings", cap["selection"]["buildings"])
for f in cap["floors"]:
    m = f.get("metadata") or {}
    print(
        f"level {f['source']['level']:>3} status={f['status']} "
        f"extent=({m.get('xmin', 0):.0f}..{m.get('xmax', 0):.0f}, {m.get('ymin', 0):.0f}..{m.get('ymax', 0):.0f}) "
        f"unit={m.get('areaUnit')} viewBox={(f.get('drawing') or {}).get('viewBox')} "
        f"layers={len((f.get('drawing') or {}).get('layers', []))} warnings={len(f.get('warnings', []))}"
    )
