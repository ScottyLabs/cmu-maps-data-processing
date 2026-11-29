"""Load the FMS building / floor / room reports."""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache

from .common import SUPPLEMENT, read_json


def _records(kind):
    out = []
    for p in sorted((SUPPLEMENT / "reports").glob(f"{kind}-page-*.json")):
        out.extend(read_json(p)["records"])
    return out


def _num(s):
    try:
        return float(str(s).replace(",", ""))
    except ValueError:
        return None


@lru_cache(maxsize=1)
def buildings():
    return {r["Building Code"]: r for r in _records("buildings")}


@lru_cache(maxsize=1)
def floors():
    return {(r["Building"], r["Floor"]): r for r in _records("floors")}


@lru_cache(maxsize=1)
def rooms():
    """(fms_id, floor) -> {room number -> record}."""
    out = defaultdict(dict)
    for r in _records("rooms"):
        r["area_sf"] = _num(r.get("Area"))
        out[(r["Building Code"], r["Floor"])][r["Room #"].strip()] = r
    return out
