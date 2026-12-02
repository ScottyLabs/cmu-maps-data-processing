"""Unit tests for the pipeline's core algorithms on small synthetic inputs.

Run from pipeline/:  python -m pytest -q tests
They need no capture, build directory or network access.
"""
from __future__ import annotations

import collections
import math

import numpy as np
import pytest
from shapely.geometry import LineString, Point, Polygon, box

from fmsmap import assemble, directions, graph, lidarcheck, navmesh, units


# ---------------------------------------------------------------- floor graph

def _synthetic_floor():
    """A corridor (0-30 x 0-3) with three rooms above it: A and B have doors onto the
    corridor, C is sealed. Walls are drawn on every boundary."""
    rooms = {"cor": {"type": "Corridor", "name": "100"},
             "a": {"type": "Office", "name": "101"},
             "b": {"type": "Office", "name": "102"},
             "c": {"type": "Office", "name": "103"}}
    geom = {"cor": box(0, 0, 30, 3), "a": box(0, 3, 10, 10), "b": box(10, 3, 20, 10), "c": box(20, 3, 30, 10)}
    walls = [LineString([(0, 0), (30, 0), (30, 10), (0, 10), (0, 0)]),
             LineString([(0, 3), (30, 3)]), LineString([(10, 3), (10, 10)]), LineString([(20, 3), (20, 10)])]
    # door symbols (leaf and swing) at x = 5 and x = 15 on the corridor wall
    doors = [LineString([(4.4, 3.0), (4.4, 4.1), (5.6, 3.0)]), LineString([(14.4, 3.0), (14.4, 4.1), (15.6, 3.0)])]
    return rooms, geom, walls, doors


def _components(edges, nodes):
    comp, k = {}, 0
    for s in nodes:
        if s in comp:
            continue
        stack, comp[s] = [s], k
        while stack:
            u = stack.pop()
            for w in edges.get(u, {}):
                if w not in comp:
                    comp[w] = k
                    stack.append(w)
        k += 1
    return comp


def test_floor_graph_connects_rooms_with_doors_and_never_crosses_walls():
    rooms, geom, walls, doors = _synthetic_floor()
    nodes, edges, stats, room_node, walk_nodes, kinds, segs = navmesh.floor_graph(
        "T", "1", rooms, geom, None, walls, doors, None)
    assert stats["wall_touching_edges"] == 0
    comp = _components(edges, nodes)
    # A and B reach the corridor; the sealed room C keeps a node but no edge
    assert comp[room_node["a"]] == comp[room_node["b"]] == comp[walk_nodes["cor"][0]]
    assert not edges.get(room_node["c"])
    # no edge passes through the sealed room
    inner_c = geom["c"].buffer(-0.3)
    for a, nb in edges.items():
        for b in nb:
            assert not LineString([nodes[a][1:], nodes[b][1:]]).intersects(inner_c)
    # corridor segments are produced, with a width close to the corridor's 3 m
    widths = [s["width"] for s in segs if s["kind"] == "corridor" and s["length"] > 5]
    assert widths and all(2.0 <= w <= 3.6 for w in widths)


def test_floor_graph_is_deterministic():
    rooms, geom, walls, doors = _synthetic_floor()
    a = navmesh.floor_graph("T", "1", rooms, geom, None, walls, doors, None)
    b = navmesh.floor_graph("T", "1", rooms, geom, None, walls, doors, None)
    assert a[0] == b[0] and a[1] == b[1]


# ---------------------------------------------------------------- vertical repair

def test_repair_vertical_links_where_the_spaces_stack():
    # floor 1: a long corridor with nodes at both ends; floor 2: a small corridor over the east end
    rooms = {"1": {"c1": {"type": "Corridor"}}, "2": {"c2": {"type": "Corridor"}}}
    geom = {"c1": box(0, 0, 30, 2), "c2": box(24, 0, 30, 2)}
    walk_nodes = {"c1": ["w", "e"], "c2": ["n2"]}
    xy = {"w": (1, 1), "e": (29, 1), "n2": (27, 1)}
    links = graph.repair_vertical("T", rooms, geom, {}, walk_nodes, [], xy)
    assert len(links) == 1
    a, b = links[0][:2]
    assert {a, b} == {"e", "n2"}          # the east node, not the first one listed


# ---------------------------------------------------------------- room rings

def test_self_crossing_ring_is_repaired_as_written():
    bow = Polygon([(0, 0), (4, 4), (4, 0), (0, 4), (0, 0)])
    assert not bow.is_valid
    stats = collections.Counter()
    fixed = assemble._valid_as_written(bow, stats)
    assert fixed.is_valid and fixed.geom_type == "Polygon" and fixed.area > 3.9
    assert stats["repaired_ring"] == 1
    ok = box(0, 0, 3, 3)
    assert assemble._valid_as_written(ok, collections.Counter()) is ok
    # a hole sharing a vertex with the shell is valid and must be left alone
    holed = Polygon([(0, 0), (6, 0), (6, 6), (0, 6)], [[(0, 0), (2, 1), (1, 2)]])
    if holed.is_valid:
        assert assemble._valid_as_written(holed, collections.Counter()) is holed
    holed2 = Polygon([(0, 0), (6, 0), (6, 6), (0, 6)], [[(2, 2), (4, 2), (4, 4), (2, 4)]])
    assert assemble._valid_as_written(holed2, collections.Counter()) is holed2


# ---------------------------------------------------------------- directions

def test_turns_are_judged_on_long_legs_only():
    assert directions._turn(0.0, math.radians(90)) == "turn left"
    assert directions._turn(0.0, math.radians(-90)) == "turn right"
    assert directions._turn(0.0, math.radians(20)) == "continue"
    assert directions._turn(0.0, math.radians(170)) == "turn around"
    # an L-shaped route with a 1 m jog before the corner: one turn, not two
    xy = {"r": (0, -1), "a": (0, 0), "b": (10, 0), "j": (10, 1), "c": (10.5, 1.0), "d": (10.5, 12)}
    segs = {"s1": {"kind": "corridor", "name": "corridor 100", "space": "corridor 100", "nodes": ["a", "b"]},
            "s2": {"kind": "corridor", "name": "corridor 100", "space": "corridor 100", "nodes": ["b", "j", "c"]},
            "s3": {"kind": "corridor", "name": "corridor 200", "space": "corridor 200", "nodes": ["c", "d"]},
            "dr": {"kind": "door", "name": "door", "nodes": ["r", "a"]}}
    steps = directions.steps(["r", "a", "b", "j", "c", "d"], xy, segs, directions.edge_index(segs),
                             room_name={"r": "101", "d": "205"})
    kinds = [s["kind"] for s in steps]
    assert kinds[0] == "start" and kinds[-1] == "end"
    assert kinds.count("turn left") == 1 and "turn right" not in kinds


# ---------------------------------------------------------------- lidar decision rule

def _sc(*rows):
    return [{"theta": t, "height_rho": h, "outline_iou": o} for t, h, o in rows]


def test_lidar_rule_needs_score_and_margin_over_the_other_orientation():
    D = lidarcheck.decide
    # clear win over the opposite orientation
    assert D(_sc((10, 0.7, None), (190, -0.2, None)), "height_rho", 0.3, 0.2) == 0
    # margin too small
    assert D(_sc((10, 0.5, None), (190, 0.4, None)), "height_rho", 0.3, 0.2) is None
    # winner below the minimum
    assert D(_sc((10, 0.25, None), (190, -0.5, None)), "height_rho", 0.3, 0.2) is None
    # two candidates of one orientation and nothing else: no orientation decision
    assert D(_sc((10, 0.8, None), (22, 0.1, None)), "height_rho", 0.3, 0.2) is None
    # the margin is taken against other orientations only, not a refinement of the winner
    assert D(_sc((10, None, 0.80), (21, None, 0.79), (190, None, 0.70)), "outline_iou", 0.4, 0.04) == 0


def test_wall_alignment_recovers_a_known_shift():
    ref = [np.array([(0, 0), (20, 0), (20, 12), (0, 12), (0, 0)], float),
           np.array([(8, 0), (8, 12)], float), np.array([(0, 5), (8, 5)], float)]
    moved = [r + np.array([3.0, -2.0]) for r in ref]
    shift, ratio = lidarcheck.wall_alignment(moved, ref)
    assert abs(shift[0] + 3.0) <= 0.5 and abs(shift[1] - 2.0) <= 0.5
    shift0, ratio0 = lidarcheck.wall_alignment(ref, ref)
    assert math.hypot(*shift0) <= 0.5 and ratio0 > 1.2


# ---------------------------------------------------------------- residential units

def _units_case():
    """Building T: a corridor (reachable from outdoors) and three islands on floor 1:
    two pure apartment units at the outer wall (u1 is 1 m clear of the corridor), one
    apartment sharing a wall with the corridor (u3), and an office island. Outdoor nodes run along y = -10."""
    geom = {"cor": box(0, 0, 4, 10), "u1": box(5, 0, 10, 10), "u2": box(10, 0, 16, 10),
            "u3": box(-6, 0, 0, 10), "off": box(16, 0, 22, 10)}
    rooms = {"T": {"1": {"cor": {"type": "Corridor"}, "u1": {"type": "Default"}, "u2": {"type": "Default"},
                         "u3": {"type": "Default"}, "off": {"type": "Office"}}}}
    prov = {"cor": {"ficm": "W01"}, "u1": {"ficm": "950"}, "u2": {"ficm": "950"}, "u3": {"ficm": "950"},
            "off": {"ficm": "310"}}
    out, xy = {}, {}

    def node(n, rid, x, y, code="T"):
        out[n] = {"floor": {"buildingCode": code, "level": "1"}, "roomId": rid, "neighbors": {},
                  "coordinate": {"latitude": 0, "longitude": 0}}
        xy[n] = (x, y)

    def link(a, b):
        out[a]["neighbors"][b] = {"dist": 1.0}
        out[b]["neighbors"][a] = {"dist": 1.0}
    for k, x in enumerate(range(-10, 31, 5)):
        node(f"o{k}", None, x, -10, code="outside")
    for k in range(8):
        link(f"o{k}", f"o{k + 1}")
    node("c", "cor", 2, 5)
    link("c", "o2")                                   # the building's existing entrance
    for rid, (x, y) in {"u1": (7, 5), "u2": (13, 5), "u3": (-3, 5), "off": (19, 5)}.items():
        node(rid + "a", rid, x, y)
        node(rid + "b", rid, x, y + 2)
        link(rid + "a", rid + "b")
    opts = np.array([xy[f"o{k}"] for k in range(9)])
    okeys = [f"o{k}" for k in range(9)]
    footprints = {"T": box(-6, 0, 22, 10)}
    return out, xy, rooms, geom, prov, {"T": {"defaultFloor": "1"}}, footprints, opts, okeys


def test_units_get_front_doors_only_when_unambiguous():
    out, xy, rooms, geom, prov, buildings, footprints, opts, okeys = _units_case()
    entr, stats = units.connect(out, xy, rooms, geom, prov, buildings, footprints, opts, okeys)
    doors = {out[n]["roomId"] for n in out if out[n]["roomId"] not in (None, "cor")
             and any(out[m]["floor"]["buildingCode"] == "outside" for m in out[n]["neighbors"])}
    # u1 and u2 are pure units: each gets its own door. u3 touches the corridor (a missing
    # interior door, not guessed) and the office island is not residential.
    assert doors == {"u1", "u2"}
    assert stats["unit door"] == 2 and all(e["status"] == "unit door" for e in entr)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
