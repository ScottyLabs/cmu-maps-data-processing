# Indoor navigation graph prototype

Prototype for generating per-floor routing graphs from the FMS captures instead of
hand-placing nodes. Companion to the spec doc
[Indoor Navigation Graph Pipeline — Spec](https://claude.ai/artifact/D4qAvoP6MTEVBW7phfkDuj)
(draft, Nov 2026). Everything here is prototype quality; the production version belongs in
`maps/apps/dataflow`.

## Approach

1. **Summarize** a floor from its capture: room polygons + labels (from `default.svg`),
   door openings (clustered from the door layer, or inferred from boundaries shared
   between room polygons when the floor has no door layer), stairs, elevators.
2. **Corridor spec**: the only judgment step. Which rooms are corridors, where each
   centreline runs (a short polyline), where corridors join. In the prototype Claude wrote
   these by hand from the summary text; in the pipeline it is one API call per floor.
3. **Place**: project each door onto its corridor's centreline, chain hall nodes, attach
   rooms at their centroid, link rooms-behind-rooms through their shared doors.
4. **Check**: count edges that cross wall segments (or room boundaries when there is no
   wall layer) away from an opening; connectivity; rooms left unattached.
5. **Render** the graph over the floor plan for review.

## Results

| Floor | Door layer | Rooms | Nodes / edges | Rooms attached | Edges crossing walls |
| --- | --- | --- | --- | --- | --- |
| Posner 1 (FMS-195) | yes | 59 | 146 / 157 | 44 of 56 | 11 (7%) |
| Posner 2 | yes | 87 | 238 / 253 | 71 of 80 | 25 (10%) |
| Alumni House 1 (FMS-016) | yes | 14 | 42 / 51 | 10 of 11 | 3 (6%) |
| Doherty 3 (FMS-004) | no, inferred | 87 | 258 / 313 | 73 of 76 | 32 (10%) |
| Gates 4 (FMS-110) | no, inferred | 80 | 272 / 314 | 73 of 73 | 34 (11%) |

Every floor got the right corridor skeleton in one pass; the crossings are attachment
details (spokes into the centroid of large irregular rooms, a door attached to a small
room nested inside a big one, one corridor segment not extended around a stair).

Posner 1 was also run with two rejected inputs, kept here for the record:
raw layer SVG text (`graphs/posner-1-variantA0-rawsvg.json`: ~75k tokens for half the
doors, 25 rooms, 14/77 crossings) and the rendered image only
(`specs/posner-1-variantB-image.py`: 50 rooms but 36/152 crossings, since pixel reading
is off by about a door width). Posner 1's variant-A graph predates the spec/expander
split and was placed node by node (`specs/posner-1-variantA.py`).

The crossing counts for Posner 1 are lower than in the spec doc (11 vs 23, 36 vs 57)
because the checker now exempts crossings near paired door openings; the doc's numbers
came from an earlier single-jamb summary.

## Centrelines from geometry (Voronoi medial axis)

Hand-written centrelines drift off-centre and off-angle. `scripts/skeleton.py` replaces
them: sample the corridor polygon's boundary every 25 units, build the Voronoi diagram
(shapely), keep the edges inside the polygon (the medial axis), collapse vertices closer
than 0.35 x corridor width (removes knots around columns), prune leaf branches shorter
than 2 x width (door recesses, corners), then Ramer-Douglas-Peucker each branch at
0.25 x width. The model's input shrinks to an *intent* file naming the corridor rooms
(`specs/*.intent.json`); the script writes the full spec (`specs/*.skeleton.json`).

| Floor | Hand-written centrelines | Voronoi centrelines |
| --- | --- | --- |
| Gates 4 | 34 / 314 edges crossing (11%) | 14 / 365 (4%) |
| Posner 1 | 11 / 157 (7%) | 15 / 290 (5%) |
| Doherty 4 (door layer; 112 of 139 openings inferred) | - | 9 / 252 (4%), 3 components = 3 disconnected wings on the drawing |
| NSH 4 (120 rooms) | - | 10 / 647 (2%), connected, 95 of 111 rooms |
| East Campus Garage 1 (no corridor rooms) | - | 8 / 119 (7%), all 13 rooms, one drive-aisle centreline |

Two more rules came out of these floors. A room the door layer gives no door for gets
inferred openings anyway (Doherty 4's and NSH 4's door layers covered only ~25 rooms
each). And when circulation is not drawn as a room at all (the garage deck), the intent
can name `__OPEN__`: the exterior outline minus every room polygon, skeletonized like a
corridor, with each room's longest free boundary as its opening.

Overlays: `overlays/gates-4-skeleton.png`, `overlays/posner-1-skeleton.png`. Remaining
spurs are real alcoves of the corridor polygon; wide lobbies still produce branchy
skeletons and may want a different rule. Needs shapely, so run it from the dataflow
environment.

## Capture finding

Only 118 of 484 captured floors (24%) have a door layer, and 25% a wall layer; 99% have
room polygons (`scripts/layer_coverage.py`). The floors with doors are the ones whose FMS
drawing includes the `ARCH|` reference layers; whole buildings fall on one side (Posner,
Alumni House yes; Doherty, Wean, Gates, Hunt Library no). Hence the inferred-door mode.

## Running it

Captures are downloaded with `scripts/fetch_capture.py` from inside the maps repo's
dataflow environment (it uses that repo's S3 client); the other scripts need only Python 3
and `rsvg-convert` (librsvg).

```sh
cd maps/apps/dataflow && uv run python -I <here>/scripts/fetch_capture.py main-fms-110 /tmp/caps/fms-110
F=/tmp/caps/fms-110/raw/fms/FMS-110/4
python3 scripts/summarize_floor.py $F summaries/gates-4.json > summaries/gates-4.txt
python3 scripts/place_from_summary.py summaries/gates-4.json specs/gates-4.json graphs/gates-4.json
python3 scripts/render_floor.py $F overlays/gates-4.png --width 2400 --graph graphs/gates-4.json
python3 scripts/check_graph.py $F graphs/gates-4.json summaries/gates-4.json
```

Coordinates everywhere are the floor's drawing units as FMS exports them (y negative
upward); converting to geo is the existing pipeline's placement step.

## Layout

| Path | Contents |
| --- | --- |
| `scripts/` | the five pipeline-stage prototypes plus `graph_quality.py` (old graph metrics) and `layer_coverage.py` |
| `specs/` | corridor specs per floor (the model's job), plus the two Posner 1 hand-placed variants |
| `summaries/` | summarizer output per floor (`.json` full, `.txt` as the model would see it) |
| `graphs/` | resulting graphs, `{nodes: {id: {x, y, kind}}, edges: [[a, b]]}` |
| `overlays/` | graph drawn on the floor plan: red hall, green door, blue room, purple stair |

For comparison with the hand-drawn graph, `scripts/graph_quality.py` renders any old
floor (e.g. `MI-1`, `CFA-1`) with diagonal edges in red.

## Known gaps (see the spec doc for the plan)

- Door-to-room attachment uses nearest centroid; should use polygon-boundary membership.
- Large rooms should attach just inside the door, not at the centroid.
- No API call yet: the spec step is manual here.
- No cross-floor links, no geo conversion, no corrections.
