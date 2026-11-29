"""Turn-by-turn steps for a route over the corridor network.

A route is a list of node ids. Its edges are grouped into legs by the segment they
belong to (segments.json). Turns are judged between legs at least MIN_LEG long, from each
leg's overall direction, so short jogs around a column or a doorway do not read as
turns. Legs with no turn between them merge into one walk step:
"Turn left at the junction by 4207", "Walk 38 m along corridor 4200 (past 4201-4231)".
"""
from __future__ import annotations

import math

TURN_DEG = 35.0        # smaller changes of direction read as "continue"
BACK_DEG = 150.0       # larger ones as "turn around"
MIN_LEG = 3.0          # legs shorter than this do not set a direction (m)


def edge_index(segments):
    """(node a, node b) -> segment id, both directions."""
    idx = {}
    for sid, s in segments.items():
        ns = s["nodes"]
        for a, b in zip(ns, ns[1:]):
            idx[(a, b)] = sid
            idx[(b, a)] = sid
    return idx


def _heading(p, q):
    return math.atan2(q[1] - p[1], q[0] - p[0])


def _turn(h1, h2):
    d = (math.degrees(h2 - h1) + 180) % 360 - 180
    if abs(d) >= BACK_DEG:
        return "turn around"
    if d >= TURN_DEG:
        return "turn left"
    if d <= -TURN_DEG:
        return "turn right"
    return "continue"


def steps(route, xy, segments, eidx, junction_at=None, room_name=None):
    """route: node ids; xy: node -> (x, y) metres; segments: id -> segment; eidx:
    edge_index(segments); junction_at: node -> junction name; room_name: node -> room name
    (room and doorway nodes). Returns steps: dicts with text, kind, node, metres."""
    junction_at = junction_at or {}
    room_name = room_name or {}
    legs = []                      # segment id, start node, end node, length
    for a, b in zip(route, route[1:]):
        sid = eidx.get((a, b))
        L = math.dist(xy[a], xy[b])
        if legs and legs[-1][0] == sid:
            legs[-1][2] = b
            legs[-1][3] += L
        else:
            legs.append([sid, a, b, L])
    out = []
    if room_name.get(route[0]):
        out.append({"text": f"Leave {room_name[route[0]]}", "kind": "start", "node": route[0], "metres": 0.0})
    heading = None
    walk = None                    # the walk step being built
    for sid, a, b, L in legs:
        seg = segments.get(sid, {"kind": "corridor", "name": "corridor", "space": "corridor"})
        if seg["kind"] == "vertical":
            walk = None
            heading = None
            out.append({"text": seg["name"], "kind": "vertical", "node": a, "metres": round(L, 1)})
            continue
        if seg["kind"] == "door":
            continue               # doorway stubs: leaving or entering, said at the ends
        h = _heading(xy[a], xy[b]) if L >= MIN_LEG else None
        if h is not None and heading is not None:
            turn = _turn(heading, h)
            if turn != "continue":
                where = junction_at.get(a)
                out.append({"text": turn.capitalize() + (f" at the {where}" if where else ""),
                            "kind": turn, "node": a, "metres": 0.0})
                walk = None
        if h is not None:
            heading = h
        space = seg.get("space") or seg["name"]
        if walk is not None and walk["space"] == space:
            walk["metres"] += L
            walk["past"] |= set(seg.get("past") or [])
        else:
            walk = {"kind": "walk", "node": a, "metres": L, "space": space, "past": set(seg.get("past") or [])}
            out.append(walk)
    for st in out:
        if st["kind"] == "walk":
            past = sorted(st.pop("past"))
            st["metres"] = round(st["metres"], 1)
            rng = f" (past {past[0]}–{past[-1]})" if len(past) > 1 else (f" (past {past[0]})" if past else "")
            st["text"] = f"Walk {st['metres']:.0f} m along {st.pop('space')}{rng}"
    out = [s for s in out if not (s["kind"] == "walk" and s["metres"] < 1.0)]
    dest = room_name.get(route[-1])
    out.append({"text": f"Enter {dest}" if dest else "Arrive", "kind": "end", "node": route[-1], "metres": 0.0})
    return out
