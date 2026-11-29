"""Recover stairwells and elevators that FMS files under "Public Corridor".

FMS gives most vertical circulation the corridor use code (W06). The historical
dataset labels stairs and elevators for 31 buildings; those labels train a small
gradient-boosted classifier on geometry-only features (size, shape, how the space
stacks across floors, stair/elevator linework inside it), which is then applied to
every building. Accuracy is measured with building-held-out cross-validation.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict

import numpy as np
from shapely.geometry import LineString
from shapely.strtree import STRtree
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.model_selection import GroupKFold

from . import geo, shapes
from .common import BUILD, floor_sort_key, read_json

CIRC = {"W06", "W05", "W07", "W02"}
CLASSES = ["Corridor", "Stairs", "Elevator"]
FEATURES = ["area", "short", "long", "fill", "vertices", "stack_strict", "stack_loose", "stack_span",
            "neighbours", "stair_lines", "elev_lines", "has_layers"]


def _lines(sources, level, role):
    out = []
    for src in sources:
        f = read_json(BUILD / "joined" / src["fms_id"] / f"{level}.json")
        t = geo.Rigid.from_dict(src["transform"])
        for ln in f["lines"].get(role, []):
            if len(ln) >= 2:
                out.append(LineString(t.apply_array(ln)))
    return out


def features(rooms, prov, geom, floor_meta):
    """Feature rows for every circulation-coded space: {room id: vector}."""
    rows = {}
    for code, lvls in rooms.items():
        order = sorted(lvls, key=floor_sort_key)
        circ = {lv: [rid for rid in lvls[lv] if prov[rid]["ficm"] in CIRC] for lv in order}
        trees = {lv: (STRtree([geom[r] for r in circ[lv]]) if circ[lv] else None) for lv in order}
        for i, lv in enumerate(order):
            meta = floor_meta[(code, lv)]
            stairs, elevs = _lines(meta["sources"], lv, "stair"), _lines(meta["sources"], lv, "elev")
            st, et = (STRtree(stairs) if stairs else None), (STRtree(elevs) if elevs else None)
            allp = [geom[r] for r in lvls[lv]]
            alltree = STRtree(allp)
            for rid in circ[lv]:
                p = geom[rid]
                mrr = p.minimum_rotated_rectangle
                x, y = mrr.exterior.coords.xy
                e = sorted([math.dist((x[0], y[0]), (x[1], y[1])), math.dist((x[1], y[1]), (x[2], y[2]))])
                strict = loose = 0
                span = 0
                c = p.representative_point()
                for j, other in enumerate(order):
                    if other == lv or trees[other] is None:
                        continue
                    hit_s = hit_l = False
                    for k in trees[other].query(p):
                        q = geom[circ[other][int(k)]]
                        inter = p.intersection(q).area
                        if abs(q.area - p.area) < 0.25 * p.area and inter > 0.7 * max(p.area, q.area):
                            hit_s = True
                        if q.area < 70 and (q.contains(c) or inter > 0.5 * min(p.area, q.area)):
                            hit_l = True
                    if abs(j - i) == 1:
                        strict += hit_s
                        loose += hit_l
                    span += hit_l
                def dens(tree, lines):
                    if tree is None:
                        return 0.0
                    return sum(lines[int(k)].intersection(p).length for k in tree.query(p)) / max(p.area, 1)
                nb = sum(1 for k in alltree.query(p.buffer(0.5)) if allp[int(k)] is not p)
                rows[rid] = [p.area, e[0], e[1], p.area / max(mrr.area, 1e-6), len(p.exterior.coords), strict, loose,
                             span, nb, dens(st, stairs), dens(et, elevs), 1.0 if (stairs or elevs) else 0.0]
    return rows


def historical_labels(rooms, geom):
    """{room id: class} for circulation spaces whose number carries a historical type."""
    out, groups = {}, {}
    for code, lvls in rooms.items():
        for lv, rs in lvls.items():
            old = shapes.old_floorplans().get(code, {}).get(lv, {})
            cnt = Counter(o["name"] for o in old.values())
            on = {o["name"]: o for o in old.values() if o["name"] and cnt[o["name"]] == 1}
            nc = Counter(r["name"] for r in rs.values())
            for rid, r in rs.items():
                o = on.get(r["name"])
                if o is None or nc[r["name"]] != 1 or o.get("type") in ("", None):
                    continue
                out[rid] = o["type"] if o["type"] in ("Stairs", "Elevator") else "Corridor"
                groups[rid] = code
    return out, groups


def classify(rooms, prov, geom, floor_meta):
    """Set type Stairs/Elevator on circulation spaces. Returns a report dict."""
    feats = features(rooms, prov, geom, floor_meta)
    labels, groups = historical_labels(rooms, geom)
    train = [r for r in feats if r in labels]
    X = np.array([feats[r] for r in train]); y = np.array([CLASSES.index(labels[r]) for r in train])
    grp = np.array([groups[r] for r in train])
    cv_pred = np.zeros(len(train), int)
    for tr, te in GroupKFold(n_splits=min(8, len(set(grp)))).split(X, y, grp):
        m = GradientBoostingClassifier(n_estimators=150, max_depth=3, learning_rate=0.08, random_state=0).fit(X[tr], y[tr])
        cv_pred[te] = m.predict(X[te])
    conf = defaultdict(Counter)
    for t, pr in zip(y, cv_pred):
        conf[CLASSES[t]][CLASSES[pr]] += 1
    model = GradientBoostingClassifier(n_estimators=150, max_depth=3, learning_rate=0.08, random_state=0).fit(X, y)
    ids = list(feats)
    proba = model.predict_proba(np.array([feats[r] for r in ids]))
    where = {rid: rs[rid] for lvls in rooms.values() for rs in lvls.values() for rid in rs}
    applied = Counter()
    for rid, pr in zip(ids, proba):
        r = where[rid]
        if r["type"] in ("Stairs", "Elevator") and prov[rid]["ficm"] in ("W07", "W02", "955.4"):
            continue   # FMS already says so
        if rid in labels:
            cls, src = labels[rid], "historical-label"
        else:
            k = int(np.argmax(pr))
            cls, src = (CLASSES[k], "classifier") if pr[k] >= 0.6 else ("Corridor", None)
        if cls != "Corridor" and r["type"] in ("Corridor", "Stairs", "Elevator", "", "Default"):
            if r["type"] != cls:
                r["type"] = cls
                prov[rid]["type_source"] = src
                prov[rid]["type_confidence"] = round(float(pr[CLASSES.index(cls)]), 3)
                applied[f"{cls} ({src})"] += 1
    acc = float((cv_pred == y).mean())
    report = {"training_spaces": len(train), "training_buildings": len(set(grp)),
              "cv_accuracy_building_held_out": round(acc, 4),
              "cv_confusion": {k: dict(v) for k, v in conf.items()},
              "feature_importance": dict(zip(FEATURES, [round(float(v), 3) for v in model.feature_importances_])),
              "applied": dict(applied)}
    return report
