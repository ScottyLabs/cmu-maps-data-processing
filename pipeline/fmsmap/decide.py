"""Record a reviewed pose: python -m fmsmap.decide FMS_ID CANDIDATE "evidence text" [SOURCE].

CANDIDATE is the index shown on the review sheet (aerial, or lidar from fmsmap.lidarcheck);
SOURCE is "aerial" (default) or "lidar". The pose is stored by its
rotation in config/georef_overrides.json, so later changes in candidate order do not
alter the decision.
"""
from __future__ import annotations

import sys

from .common import BUILD, CONFIG, read_json, write_json


def record(fid, cand, evidence, source="aerial"):
    g = read_json(BUILD / "georef" / f"{fid}.json")
    c = g["footprint_fit"]["candidates"][cand]
    p = CONFIG / "georef_overrides.json"
    j = read_json(p)
    j["buildings"][fid] = {"pose_theta": c["theta"], "reviewed": True, "source": source,
                           "evidence": evidence, "codes": g["codes"]}
    j["buildings"] = dict(sorted(j["buildings"].items()))
    write_json(p, j)
    return c["theta"]


if __name__ == "__main__":
    print(record(sys.argv[1], int(sys.argv[2]), sys.argv[3], *(sys.argv[4:5] or ["aerial"])))
