"""Shared paths, constants and small helpers."""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path

# The pipeline lives in pipeline/ of the data repository: inputs (captures/, datasets/old/)
# and the output (datasets/new/) are in the same checkout.
REPO = Path(__file__).resolve().parents[2]
SOURCE = Path(os.environ.get("FMS_SOURCE", REPO))
SNAPSHOT = "fms-20261106"
CAPTURES = SOURCE / "captures" / SNAPSHOT
SUPPLEMENT = CAPTURES / f"{SNAPSHOT}-supplement"
# intermediate files (extracted floors, joins, georeferencing, graph stats); git-ignored
BUILD = Path(os.environ.get("FMS_BUILD", REPO / "build"))
CONFIG = Path(__file__).resolve().parents[1] / "config"
OUT = Path(os.environ.get("FMS_OUT", REPO / "datasets" / "new"))

INCH = 0.0254
SQFT = 0.09290304
# Deterministic ids: uuid5 over stable source identities.
NAMESPACE = uuid.UUID("6f0c1e0a-2a53-5a4e-9d0e-3b2f5c1d7a11")


def stable_id(*parts: str) -> str:
    return str(uuid.uuid5(NAMESPACE, "|".join(parts)))


def read_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, obj, *, compact=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # json.dumps uses the C encoder for compact output (json.dump to a file never does);
    # the bytes written are the same either way
    if compact:
        text = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
    else:
        text = json.dumps(obj, indent=1, ensure_ascii=False) + "\n"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def floor_sort_key(level: str):
    """Order floor codes bottom-to-top: lettered basements (F..A), then numbers."""
    lv = level.upper()
    base, suffix = lv, 0.0
    if lv.endswith("M") and len(lv) > 1 and lv not in ("BM",):
        base, suffix = lv[:-1], 0.5
    special = {"SB": -2.0, "B": None, "BM": -0.6, "LL": -1.0, "G": -0.5, "M": 0.5,
               "R": 90.0, "RF": 90.0, "PH": 80.0, "EV": 85.0, "P": 70.0}
    if base.isdigit():
        return (float(base) + suffix, lv)
    if len(base) == 1 and "A" <= base <= "F":
        return (-(ord(base) - ord("A") + 1) + suffix, lv)
    if base in special and special[base] is not None:
        return (special[base] + suffix, lv)
    digits = "".join(c for c in base if c.isdigit())
    if digits:
        letters = "".join(c for c in base if not c.isdigit())
        sign = -1 if letters in ("G", "P", "B", "LL", "SB") else 1
        return (sign * float(digits) - (100 if sign < 0 else 0) + suffix, lv)
    return (50.0, lv)
