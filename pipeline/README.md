# FMS campus dataset pipeline

`pipeline/fmsmap` converts the raw FMS capture in this repository
(`captures/fms-20261106`) into the CMU Maps dataset files. It uses the historical
snapshot in `datasets/old` for footprints, the outdoor network and historical labels.
`pipeline/config/` holds the reviewed inputs that drive it. Everything needed to rebuild
the dataset is in this repository. A normal run needs no network access and no
credentials.

Contents:

1. [Reproducing the dataset](#1-reproducing-the-dataset)
2. [Outputs and expected numbers](#2-outputs-and-expected-numbers)
3. [Configuration and where it came from](#3-configuration-and-where-it-came-from)
4. [Stage by stage](#4-stage-by-stage)
5. [The navigation graph](#5-the-navigation-graph)
6. [Segments and directions](#6-segments-and-directions)
7. [Quality measures and validation](#7-quality-measures-and-validation)
8. [Determinism](#8-determinism)
9. [Tools that need network access](#9-tools-that-need-network-access)
10. [Application import test](#10-application-import-test)
11. [Known contract notes](#11-known-contract-notes)
12. [Decisions and caveats](#12-decisions-and-caveats)

## 1. Reproducing the dataset

The pipeline needs Python 3.11 or newer (tested on 3.13) and a checkout of this
repository with `captures/` and `datasets/old/`. Those are on branch
`add-s3-data-and-overview`, and the same files are in the ScottyLabs bucket.

```bash
pip install -r pipeline/requirements.txt
```

```bash
cd pipeline && python -m fmsmap
```

A full run takes about 2.5 minutes on 4 cores (3.5 under load); the graph is built in parallel per floor,
largest floors first. Each stage prints its run time.
It runs the stages `extract join georef export validate review` in order. Any subset can
be run, as long as each stage runs after the ones before it:

```bash
cd pipeline && python -m fmsmap export validate
```

| Variable | Default | Meaning |
| --- | --- | --- |
| `FMS_SOURCE` | the repository root | Where `captures/fms-20261106` and `datasets/old` are read from. |
| `FMS_BUILD` | `<repo>/build` (git-ignored) | Intermediate files: extracted floors, joins, poses, graph statistics. |
| `FMS_OUT` | `<repo>/datasets/new` | The generated dataset. By default the run overwrites the five tracked files there. |

Two runs give byte-identical files ([section 8](#8-determinism)). A run from a clean
checkout of this branch (empty `FMS_BUILD`) produces:

| File | SHA-256 |
| --- | --- |
| `all-graph.json` | `bd6fc95e9219ffcde3df638e498aea1c23dd03a992ce0a2bf5755da1a97e6e71` |
| `buildings.json` | `6ab5712df8740f1d163706622de7e16be97c9ce4e4a80bfc7214b91bfe5acf6c` |
| `floorplans.json` | `d34a93506331a672ff186fa4b5a4993fa78e52c856f2255055159a9ec36eefd2` |
| `osm-pois.json` | `49b90640da9d433f86418b1c51cf96318d475192fc3c89e79c1a3e8e2efc4339` |
| `placements.json` | `3d488caf9783ad1b12c5b4ac76e27990d9cf657685a98f098ca0db2298e78055` |
| `segments.json` | `a6e99b8af11a247a1aac6de591eb75e157d82110fd4fbc3c596c66cc6b62898f` |

Unit tests for the core algorithms (graph building, vertical repair, ring repair,
directions, the lidar decision rule, wall alignment, residential units) run on small
synthetic inputs in about a second and need no capture or network access:

```bash
cd pipeline && python -m pytest -q tests
```

They also run on every pull request that touches `pipeline/`
(`.forgejo/workflows/pipeline-tests.yml`).

Graph review images and quality figures (both optional, after `export`):

```bash
cd pipeline && python -m fmsmap.graphqa
```

```bash
cd pipeline && python -m fmsmap.graphview DH:4 GHC:4 NSH:4 ECG:1
```

`graphqa` writes `reports/graph-quality.json`. `graphview` writes the following images
to `datasets/new/review/graph/`:

- `<code>-<floor>.png`: the network view.
- `-route-centre.png`: a sample route drawn as a centre line, for testing.
- `-route-ribbon.png`: the same route drawn the way an app would show it.

## 2. Outputs and expected numbers

`FMS_OUT/floorplans/` holds the files the application imports, plus one new file:

| File | Contents |
| --- | --- |
| `buildings.json` | 95 buildings (94 with floors): code, name, footprint, hitbox, default floor, OSM id. |
| `floorplans.json` | 451 floors and 25,203 rooms: polygons in lat/lon, name, type, aliases (411). |
| `placements.json` | Per floor: geographic centre, rotation, scale 1. Positions are CAD metres (`pos = (x, -y)`), as `pdfCoordsToGeoCoords` expects. |
| `all-graph.json` | 85,998 nodes, 231,312 directed edges (metres). Indoor floors, stairs and elevators, entrances, and the outdoor network. |
| `osm-pois.json` | 34 points of interest, carried over. |
| `segments.json` (new) | The corridor network as shared segments with width, footprint and names ([section 6](#6-segments-and-directions)). The current importer ignores it. |

The run also writes:

- `FMS_OUT/manifest.json`: hashes, sizes, row counts and limitations.
- `FMS_OUT/reports/`: coverage, completeness, identity, placement, graph, validation and graph-quality reports.
- `FMS_OUT/provenance/rooms.json`: for every room, the FMS building, floor, CAD handle, inventory key, identity evidence, area check and placement tier.
- `FMS_OUT/review/`: images for review.

Compared with the copy published to the bucket on 2026-11-18:

- `buildings.json` is identical.
- Seven buildings are placed with a different pose after the lidar review (section 12),
  and the rooms and graph nodes of their floors move accordingly.
- The graph is the corridor network described below, which replaces the earlier
  straight-line graph.
- Two room labels differ (BK2 1 and HBH 2), where a space carries two room numbers of
  equal standing; the published copy predates the deterministic tie-break in the join
  stage.

| Quantity | Value |
| --- | ---: |
| Source floors in the capture | 550 |
| Exported floors (469 drawn, 451 after merging duplicates and split buildings) | 451 |
| Rooms / with a name / with a type | 25,203 / 24,951 / 24,704 |
| Placement tiers A / B / C (floors) | 139 / 238 / 92 |
| Graph nodes / directed edges | 85,998 / 231,312 |
| Rooms reachable from the outdoor network | 21,409 of 24,440 |
| Edges touching a drawn wall | 0 |
| Route stretch: median / 90th percentile (per-floor medians) | 1.109 / 1.249 |
| Turns per route (median) | 0.63 |

## 3. Configuration and where it came from

All files are in `pipeline/config/` and are reviewed by hand. Only the refresh tools in
[section 9](#9-tools-that-need-network-access) write them.

| File | What it holds | Source |
| --- | --- | --- |
| `buildings.json` | Crosswalk from FMS building id to app building code, with notes; reasons for unplaced buildings; OSM matches. | Built by matching FMS Building Details (name, address) to `datasets/old` and OSM, then reviewed. |
| `room_types.json` | FICM use code to app room type. | FICM 2006 manual codes, matched to the app's type list. |
| `export.json` | `min_tier` (default `C`: export every placed floor). | Set to `B` to drop unconfirmed placements. |
| `georef_overrides.json` | Reviewed pose decisions with their evidence; optional floor shifts; floors whose position was confirmed (`floors_reviewed`). | Walkway check, address points, aerial photo review and lidar review (written by `python -m fmsmap.decide`). |
| `osm_footprints.json` | OSM outlines and entrance nodes for 13 buildings not in the historical dataset. | OpenStreetMap via Overpass (`osmfetch`), © OpenStreetMap contributors, ODbL 1.0. |
| `osm_walkways.json` | OSM footways and entrances near buildings, for the walkway check. | Same. |
| `address_points.json` | Allegheny County address points near campus. | WPRDC resource `ddc46dc5-65bf-42d2-b67d-dd45954b25da`, converted from EPSG:2272 to WGS 84. |

## 4. Stage by stage

### extract (`extract.py`, `svg.py`, `shapes.py`)

Every captured floor SVG is parsed.

- **Room polygons** come from the `FMS_SELECT` layer. Arcs are flattened to 0.05 m and
  invalid rings are repaired with `make_valid`.
- **Other layers.** Wall lines (`A-WALL`), door symbols (`A-DOOR`), stair linework and the
  gross outline (`A-SPAC-EXTR`) are kept where the drawing has them.
- **Units.** SVG pixels are converted to CAD metres using each floor's physical bounds
  from the capture metadata.
- **Duplicates.** Where a floor was captured more than once, the record with the better
  status and workspace wins.

### join (`join.py`, `inventory.py`)

Each polygon gets an identity from the FMS room inventory. The evidence is tried in this
order:

1. Room-number text inside the polygon.
2. A leader line from a number placed outside.
3. A unique area match. Also `area-relaxed`: real rooms whose label is missing from the
   drawing, matched within a looser tolerance when only one candidate fits.

Inventory areas double as a scale check on every floor. FICM use codes map to app room
types through `room_types.json`. Ties between two room numbers of equal standing break
on the lower number, so runs are deterministic.

### georef (`georef.py`, `fitshape.py`, `rasterreg.py`, `duplex.py`, `doorcheck.py`, `corecheck.py`)

Each floor gets a rigid transform (rotation, translation; the scale is fixed by the CAD
units). There are three evidence tiers:

- **A: room control (139 floors).** Rooms with the same number in `datasets/old` give
  point pairs. RANSAC fits the transform; residuals are 0.3–2 m.
- **B: footprint fit (238 floors).** The building's stacked above-ground outline is
  registered onto its footprint, trying every rotation. Footprints come from
  `datasets/old`, or from `osm_footprints.json` for the 13 new buildings. A fit is
  accepted when the best pose clearly beats the runner-up. On the 21 buildings where tier
  A gives the truth, every fit that met this margin was correct (16 of 16). Tier B also
  covers poses settled by the walkway check, county address points, aerial review or
  lidar review.
- **C: unconfirmed (92 floors).** Two poses score about the same, the drawing covers
  only part of the footprint, or the shaft check failed. The export uses the
  better-scoring pose.

Supporting steps:

- **Cross-floor registration.** Some floors are drawn with a different CAD origin. They
  are detected and re-registered against their neighbours by FFT correlation of room
  rasters and walls.
- **Duplex halves.** Each Greek Quad outline is cut in two, in proportion to the houses'
  floor areas, so each half holds its own house's address point.
- **Unit positions.** The Roselawn rows are fitted so each unit's rooms sit on that
  unit's address point.
- **Walkway check.** OSM walkways that meet the outline are compared with the drawing's
  exterior doors.
- **Shaft check.** Elevators and stairs must stack across a building's floors. Nine
  floors whose shafts stack clearly better after a small shift (up to 5.5 m) are moved.
  Floors whose shafts do not stack, and floors placed by a long registration slide with
  nothing to confirm it, drop to tier C (20 floors). A floor whose walls were confirmed
  to line up with its neighbours (`floors_reviewed` in `georef_overrides.json`) is kept.
- **Lidar review** (`lidarcheck.py`, `lidar.py`; a review tool, not part of the run). The
  2019 USGS lidar point cloud is compared with each footprint-fit candidate. The height
  test asks whether the roof is taller over the floors that cover only part of the
  building; the outline test compares the lidar roof with the floors above grade.
  Both tests were validated on the buildings whose pose is known: height decided 11 and
  outline 10, all correctly. Each decision was also checked by eye on the review sheet
  before it was recorded in `georef_overrides.json` (source `lidar`, with the measured
  scores). Section 12 lists the decisions.

### export (`export.py`, `assemble.py`, `cores.py`, `graph.py`, `navmesh.py`, `visgraph.py`, `segments.py`, `geo.py`, `voids.py`)

This stage builds rooms, buildings, placements and the graph, and writes the dataset,
manifest, provenance and reports.

- **Rooms.** Each room is converted to lat/lon through its floor's pose, using the app's
  metres-per-degree constants. Slivers under 0.05 m² are dropped. Every ring is checked
  as written (rounded lat/lon); one that crosses itself there is snapped to a 1 mm grid
  and repaired (two small shafts in Mellon Institute). Aliases and specific types come
  from `datasets/old` where a historical room covers the new one.
- **Split building.** FMS building 003 (Baker-Porter) is split into `BH` and `PH`, by
  which historical footprint contains each space.
- **Stairs and elevators** (`cores.py`). FMS files most of them under "Public Corridor".
  The historical labels for 20 buildings train a gradient-boosted classifier on geometry
  alone: area, short and long side, fill, vertex count, stacking across floors,
  neighbours, stair linework and elevator linework. Building-held-out accuracy is 82%.
  Historical labels are used where they exist (447 spaces) and the classifier elsewhere
  (669 spaces). Extending the features (overlap with any space above and below, overlap
  with spaces FMS itself codes as stairs or elevators, shape, floor position, distance
  to the outer wall) and dropping training labels whose historical room does not match
  the new space in size and position were both tried. Held-out accuracy stayed within
  a point of 82% either way, which is within the noise of 20 training buildings, so the
  original features and labels are kept.
- **Navigation graph**: [section 5](#5-the-navigation-graph).

### validate (`validate.py`)

The five files are checked against the application's Pydantic models. The checks are:

- references across files;
- graph symmetry;
- connectivity;
- five sample routes: same floor, cross floor, building to building, across campus, and
  residence to academic building.

Results are in `reports/validation.json`.

### review (`review.py`, `render.py`)

This stage draws the campus overview and the orientation sheets.

## 5. The navigation graph

The graph is built floor by floor (`navmesh.floor_graph`, run in parallel). Floors are
then joined vertically and to the outdoor network (`export.build_graph`). Every number
below is a constant at the top of `navmesh.py`, `visgraph.py`, `segments.py` or
`directions.py`.

The design goals, in order:

1. No edge crosses a drawn wall.
2. Routes never pass through someone's room.
3. Every route along a corridor uses the same edges (a corridor network, like roads on a
   road map).
4. Each node has a job.
5. The output is deterministic.

### 5.1 Walkable space

1. **Walls.**
   - With a wall layer (114 floors), `A-WALL` lines become walls 0.12 m thick
     (`WALL_HALF` 0.06). Each `A-DOOR` symbol's convex hull, grown by 0.45 m
     (`DOOR_OPEN`), clears the wall across its doorway.
   - Without one (337 floors), the space outlines are the walls. They are opened at the
     portals that the room-link rules in `graph.room_links` accept: two spaces sharing a
     boundary, at the middle of the shared edge.
2. **Region.** All spaces are merged.
   - Gaps up to 0.9 m are closed (`CLOSE` 0.45, buffer out then in).
   - With drawn walls, gaps up to 6 m are closed (`CORRIDOR_GAP` 3.0). This recovers
     corridors the FMS inventory leaves out.
   - Floors without walls whose gross outline is mostly unlisted area (garage decks, 39
     floors) use the outline as the region (deck mode). Every room there gets an
     inferred door onto the deck at the middle of its longest edge facing it (148 doors).
3. **Raster.**
   - The region is rasterised at 0.15 m: `res = max(0.15, sqrt(area / 1.2e6))`.
   - Walls are grown by one cell. A step between two free cells is then at most
     res·√2 long and stays at least res/√2 from every wall point, so even an
     unsimplified pixel path cannot touch a wall.
   - Every cell records its owner (index of the space covering it, or -1 for a wall band
     or gap).
4. **Walkable circulation.** This is the free area of circulation spaces (`NAV_WALK`:
   corridor, vestibule, ramp, stairs, elevator and so on, plus parking). Inside drawn
   walls it also includes unlisted free area after a 0.4 m opening, which removes thin
   bands. Pieces under 1 m² are dropped.

### 5.2 Corridor centreline

- **Skeleton.** The walkable circulation raster is thinned to a one-pixel skeleton
  (`skimage.morphology.skeletonize`). Dead ends under 1.5 m are pruned (`SPUR`).
- **Seeds.** Every connected piece of free space needs one. A piece with no skeleton is
  seeded at its stairs and elevators, or else at its largest room (corridor-less suites
  and houses).
- **Joining islands.** Skeleton islands are joined to the largest network by repeated
  least-cost searches (`skimage.graph.MCP_Geometric`). A step costs 1 in circulation and
  4 in a room (`OTHER_ROOM`); walls cannot be crossed. Islands no path reaches stay
  apart.

### 5.3 Rooms, doorways and openings

- **Anchor.** Each room's anchor is its free cell farthest from walls (from the distance
  transform).
- **Main path.**
  - One least-cost search from the main network reaches every anchor, with the same
    costs. A path therefore stays in corridors, enters its room by the nearest opening,
    and passes through another room only for a suite.
  - The middle of the first run of cells outside the room on that path is the room's
    doorway node.
  - Doorway nodes are filed under their room's id. The app treats every node carrying a
    room's id as that room, so a route ends at the room's nearest doorway.
- **Other openings** (`_openings`).
  - An opening is a connected piece, under 3 m², of free cells in a wall band, or cells
    where two spaces touch. Each opening not on a room's main path gets a doorway node
    at its middle.
  - It is joined to the other side (the corridor network, or the neighbouring room) and,
    when allowed, through the room to the room's anchor.
  - A path end that lands between centreline nodes is joined to the nearest corridor
    node it can see (3,936 joins).
- **Private rooms.** `PASS_THROUGH` covers `NAV_WALK` plus `Default`, `Dining`, `Study`,
  `Library`, `Food` and untyped spaces. Every other type is private.
  - A private room is joined through its interior to one door only: its main path.
  - Its other doors onto circulation are reached from the corridor only (5,156 doors). A
    route can end at them but cannot pass through the room.
  - A door between two private rooms is added only when one of them has no other way
    out (a suite).
- **Rooms with no opening.** Closets, shafts and column enclosures with no opening in
  the drawing (307) keep one node with no edges, so they still exist in the dataset.

### 5.4 Simplification

- **Pixel chains.** Every chain is simplified with Ramer–Douglas–Peucker at 0.35 m
  (`RDP_EPS`), constrained by the walls: a shortcut is taken only if the straight segment
  stays clear of every wall and inside the region.
- **Tidying** (`tidy`). Rooms and doorways are never moved or removed. Every new or
  moved edge is checked against the walls.

| Step | Campus total | What it does |
| --- | ---: | --- |
| straight spokes | 10,328 | A doorway joins the nearest corridor edge within 4 m (`SPOKE`) at the foot of the perpendicular. The foot snaps to an end within 0.75 m; otherwise a node is inserted. The traced tail is replaced. |
| contraction | 29,591 | Edges under 1.5 m (`CORRIDOR_JUNCTION`) merge into the busier end. The corridor axis is never moved onto a doorway: both ends must be free corridor nodes. This merges junction clusters into one junction. |
| straightening | 6,957 bends | Each run of degree-2 nodes between junctions is simplified as one polyline with wall-constrained RDP at 1 m (`RUN_EPS`). |
| stub pruning | 2,066 | Dead ends with no room or doorway at their end are removed. |
| gap repair | 2,773 + 2,403 | A doorway gets one direct link to a corridor node (and one to another doorway) only where the graph path is more than twice the straight line (`CORRIDOR_REPAIR_RATIO` 2.0). The line must be 3–30 m long, clear of walls, and must not cross a private room. This repairs corridor pieces the centreline misses without cutting corners. |

- **Open areas** (`_open_areas`). Some areas fit a circle of radius 4 m (`OPEN_RADIUS`):
  parking decks, atria and big lobbies (42 areas). A centreline there is a poor walking
  line, so these areas are given a visibility graph instead:
  - nodes at the area's inside corners (3,360), plus the doorways and centreline nodes
    already there;
  - each node linked to its 6 nearest visible neighbours within 40 m (20,292 links);
  - no link crosses a private room.
- **Wall check.** A final pass counts edges that touch a wall (`wall_touching_edges`).
  It is 0 on every floor.

### 5.5 Between floors, buildings and outdoors (`graph.py`, `export.build_graph`)

- **Vertical edges** join stairs or elevators that overlap between consecutive floors
  (1,002). Where FMS records a stair on one floor only, the stair is joined to the
  corridor above or below it (230 landings). Consecutive floors still unconnected are
  joined through their best-stacked small spaces, skipping small mezzanines (22,
  labelled `inferred`). Each such link starts and ends at the node of each space nearest
  the area where the two spaces overlap, and is listed with its horizontal offset in
  `BUILD/inferred-vertical.json`. Five links join buildings at the same level.
- **Entrances**, in order of evidence:
  1. OSM entrance nodes within 15 m of circulation.
  2. Exterior doors in the drawing within 25 m of an outdoor path: door symbols on the
     outer wall, or corridors and stairs reaching it on floors near grade.
  3. For buildings with neither, the outdoor node nearest to ground-floor circulation,
     within 25 m.
  4. For buildings still without an entrance (houses and small office buildings whose
     ground floor has no corridor, or whose nearest path is further away), the nearest
     node of any ground-floor room, preferring circulation, then rooms people pass
     through, joined to an outdoor node within 45 m (`REACH_ROOM`) along a straight line
     that crosses no other building. Reported as `inferred (room)`; it links 12 campus
     buildings, among them the three Roselawn rows, Henderson and Spirit houses,
     Margaret Morrison Apartments A and B, and 205, 311 and 319 South Craig.
- **Residential units** (`units.py`). Row houses and garden apartments are drawn as
  units with no shared corridor, so each unit is its own island. An island is joined
  only when it holds a residential space (FICM 9xx) and nothing but those and stairs,
  and touches no corridor, vestibule, ramp or elevator of the building (that would be a
  missing interior door, which is not guessed). Then a unit on the default floor or the
  floor below that reaches the outer wall gets a front door (as in step 4, within 45 m),
  and a unit stacked over or under a reachable residential space of the next floor gets
  an inferred stair to it. 18 front doors and 20 unit stairs, reported as `unit door`
  and `unit_stair`.
- **Outdoor network and POIs** are carried over from `datasets/old`.
- **Coordinates.** Node positions are converted to lat/lon with the floor's pose. Edge
  `dist` is in metres. The app costs edges by geometric distance anyway.

### 5.6 Alternative builders

`navmesh.BUILDER` selects the builder. All three share sections 5.1–5.3 and 5.5.

| Builder | Nodes | Directed edges | Median stretch | 90th pct. | Turns per route | Reachable rooms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `"corridor"` (default, published) | 85,998 | 231,312 | 1.109 | 1.249 | 0.63 | 21,409 |
| `"visibility"` (`visgraph.py`) | 107,697 | 332,600 | 1.006 | 1.058 | 1.11 | 20,930 |
| `"centreline"` (earlier) | 84,762 | 246,700 | 1.092 | 1.221 | — | 20,857 |

- **`corridor`** is what the app should show: one shared axis per corridor, and about
  half the turns of the visibility graph. Routes are about 10% longer than the shortest
  possible walk because they keep to the middle of the corridor. The route length is
  measured along the drawn axis, which is what a person following the drawn route
  walks.
- **`visibility`** is a pruned visibility graph built for exact distances:
  - The walkable raster is vectorised. Corners (about 0.2 m off each wall line),
    doorways (a node every 3 m along wide openings, `DOOR_SPACING`) and room nodes are
    joined by every line of sight up to 60 m that passes its corners on the outside.
    Lines are checked on the raster, and near walls against the exact polygon and wall
    lines.
  - Only lines on a shortest path between two terminals are kept (scipy `csgraph`
    Dijkstra). A greedy spanner with t = 1.02 drops lines the graph already matches
    within 2%, and corners closer than 1 m merge (`MERGE`).
  - Finally, only edges on some room-to-room shortest route are kept, where (as in the
    app) a route may start and end at any node of a room. Each room node keeps its own
    shortest way out.
  - Pieces that the traced graph connects but the visibility graph does not are joined
    along the traced path (`_repair_with_old`).
- **`centreline`** is the earlier tidy, with shortcuts at a 1.4 ratio (`SHORTCUT_RATIO`),
  so it cuts corners.

## 6. Segments and directions

### 6.1 `segments.json` (`segments.py`, written by `export.py`)

The graph is cut into the pieces a person would name. Each record has an `id`, a `kind`,
its `floors`, the graph `nodes` it runs through in order (so an app can map a route's
edges to segments), `length` and `width` in metres, and a `name`. Coordinates are
compact `[lat, lon]` arrays.

| Kind | Count | Geometry | Name |
| --- | ---: | --- | --- |
| `corridor` | most | `axis` polyline and `footprint` polygon | `corridor 4200 past 4201–4231`, `the hallway`, `the open area`, `parking 101` |
| `junction` | one per network node of degree ≥ 3 | point and disc footprint | `junction by 4207` (nearest named doorway within 8 m) |
| `door` | one per doorway stub | none (it is short) | `door to 4213`, `into 4213` |
| `vertical` | one per stair or elevator link | the stair or shaft polygon on each floor | `Take the stairs/elevator … to floor N` |

The fields are computed as follows.

- **Corridor chains.** Network nodes are graph nodes that are neither rooms nor
  doorways. Chains of network edges between break nodes (degree ≠ 2) form one segment
  each.
- **Width.** Twice the median half-width sampled every metre along the axis. Half-width
  is the distance transform of the walkable raster plus the 0.21 m wall margin. It is
  clamped to 0.9–12 m.
- **Footprint.** The axis buffered by half the width (flat caps, mitred joins) and
  clipped to the walkable region.
- **Name.**
  - The corridor space the axis mostly runs in, by length, gives the FMS number.
  - An axis in no listed corridor is `the hallway` if narrower than 4 m (`OPEN_WIDTH`),
    else `the open area`.
  - `past` is the first and last room, by name, whose doorways attach to the chain.
- **Determinism.** All iteration is sorted, so names and ids are stable.

### 6.2 Directions (`directions.py`)

`steps(route, …)` turns a node route into steps:

- A route's edges are grouped into legs by segment. Door stubs are absorbed: leaving and
  entering are said at the ends.
- Turns are judged between legs at least 3 m long (`MIN_LEG`), from each leg's overall
  heading, so jogs around a column or into a doorway do not read as turns. A change
  under 35° is "continue"; 150° or more is "turn around".
- Consecutive legs in the same space with no turn merge into one walk step.
- Example: `Leave 4519` → `Walk 30 m along corridor 4500 (past 4001–4902)` →
  `Turn left at the junction by 4306` → `Walk 12 m along corridor 4300` → `Enter 4213`.

### 6.3 Route views (`graphview.py`)

For each floor given, `graphview` picks a sample route within the floor's largest
connected component. It then draws:

- **Network view.** Each edge is drawn as thick as the number of room-to-room routes
  that use it; unused edges are hidden. Nodes are marked by role and plain bends are
  hidden.
- **Centre-line view.** The route as a line, with its length, turn count and whether it
  crosses a private room.
- **Ribbon view.** The route buffered by each segment's width and clipped to the
  footprint. It has white direction arrows every 6 m along the route as one continuous
  line; arrows within 1.5 m of a corner sharper than 30° are skipped, so they never
  overlap. Turns are numbered and the step list is printed beside the route.

## 7. Quality measures and validation

`python -m fmsmap.graphqa` measures every floor and writes `reports/graph-quality.json`.
It covers 378 floors and 153,047 room pairs.

- **Stretch.**
  - Routes are room to room as the app routes them: from any node of room A to any node
    of room B. Graph length is Dijkstra over the floor graph.
  - The reference is the shortest walk between the same points, from fast marching on
    the walkable raster (scikit-fmm). Fast marching follows any direction, not only grid
    moves. The reference may not cross private rooms other than its two ends.
  - Sources: 16 rooms per floor, evenly spaced in sorted order; pairs under 5 m are
    skipped.
  - Reported per floor as median, 90th percentile and share over 1.3. The campus figure
    is the median of the floor medians.
- **Turns per route.** The number of turn steps `directions.steps` produces.
- **Shared-length ratio.** The length of distinct segments used, over the total route
  length. 1.0 means routes share segments rather than running side by side.
- **Wall check.** `wall_touching_edges` in `reports/graph.json`.

## 8. Determinism

- Room, node and segment ids are UUIDv5 values over source identities (`common.stable_id`),
  never random.
- Every set or dict that decides an outcome is iterated in sorted order. This covers
  grouping, junction naming, door-to-room assignment, and tie-breaks in the join stage.
- Parallel floor jobs return results that are merged in floor order.
- Two full runs with different `PYTHONHASHSEED` values produce byte-identical files.

## 9. Tools that need network access

These tools are not needed to reproduce the dataset. They refresh or extend the
reviewed inputs.

| Command (from `pipeline/`) | Purpose | Needs |
| --- | --- | --- |
| `python -m fmsmap.osmfetch` | Refresh `osm_footprints.json` and `osm_walkways.json`. | Overpass API |
| `python -m fmsmap.aerial [fms id …]` | Aerial review sheets for tier C buildings (`AERIAL_YEAR=2017` or `2022`). | `services.pasda.psu.edu` |
| `python -m fmsmap.lidarcheck [fms id …]` | Validate the lidar tests on the buildings with known pose, score every unconfirmed building, and draw review sheets (`review/lidar/`). `--floors` checks wall alignment of floors the shaft check downgraded. | `s3-us-west-2.amazonaws.com` (USGS 3DEP point clouds); `laspy`, `lazrs`, `pyproj` |
| `python -m fmsmap.decide <fms id> <candidate> "reason" [aerial\|lidar]` | Record a reviewed pose in `georef_overrides.json`. | none |
| `python -m fmsmap.completeness` | Trace every source building, floor, space and room to the export. | none |
| `python -m fmsmap.publish <backup label>` | Back up, upload and hash-verify the dataset in the bucket. | S3 credentials `TEMP_DEV_S3_*` (vault `maps/dev`) |

## 10. Application import test

`pipeline/apptest/README.md` explains how to load the output into a throwaway CMU Maps
instance: PostgreSQL 16, the server in no-login mode, and the application's own
importer reading local files (`run_import.py`) or S3 (`run_import_s3.py`).

- `api_check.py` exercises search and eight routes.
- `coordcheck.ts` compares node positions with the application's own
  `pdfCoordsToGeoCoords`.

Result for this graph:

- Every table's row count matches the manifest: 95 / 451 / 25,203 / 411 / 85,998 /
  231,312 / 34.
- Search works and all eight routes compute. Routes from Gates into buildings that the
  second-stage entrances and unit links connect (Roselawn 2 and 3, Henderson, Spirit,
  Margaret Morrison B, CC, 205 and 319 South Craig) compute as well.
- Coordinates match within 0.85 mm on 80,358 indoor nodes; the mean error is 0.39 mm.

## 11. Known contract notes

- `buildings.json` keeps `hitbox` because the importer reads it, although the dataflow
  Pydantic model forbids the field. `osmId` is an empty string where the historical
  record had none.
- The app labels route distances "ft", but every dataset stores metres. `NavCard.tsx`
  and `NavHeader.tsx` should print "m".
- Floor codes are the FMS codes (`A`, `1M`, `LL`, `B.5`, …).
- All 74 historical buildings are kept; `WF` has no floors.

## 12. Decisions and caveats

### Placement review with lidar

The placements that were unconfirmed (128 floors in 42 buildings) were reviewed against
the 2019 USGS lidar (`python -m fmsmap.lidarcheck`, section 4). A test counted only when
it passed the thresholds fixed on the buildings with known pose, and only after the review
sheet showed why. Recorded in `config/georef_overrides.json` with the scores:

| FMS | Building | Pose | Evidence |
| --- | --- | --- | --- |
| 256 | Fifth 4721 | turned 180° | Height: rho +0.72 against -0.67. The top floor lies on the taller L of the roof. |
| 258 | Clyde House | turned 180° | Height: 0.63 against at most 0.08. The top floor covers the high centre of the roof. |
| 236 | 319 South Craig | turned 96° | Height: 0.39 against at most 0.09. The top floor's two blocks sit on the two gabled roofs. |
| 068 | Margaret Morrison Apartments A | turned 180° | Outline: IoU 0.897 against 0.830. The stepped bays follow the roof edge; the old pose ran 2–3 m past it. |
| 227 | Winthrop 4609 | turned 90° | Outline: 0.826 against at most 0.676. The old pose overhung the roof and left a third of it uncovered. |
| 225 | Henry 4616 | turned 180° | Outline: 0.771 against 0.688. The upper floors' wing now lies on roof, not over open ground. |
| 187 | Bakery Square 2 | turned 13° | Outline: 0.612 against 0.541. The old pose left a third of the floor over open ground. |
| 041, 252, 272, 063 | PTC, 205 South Craig, Henry 4618, Woodlawn | confirmed | Height and/or outline confirm the pose already used. |

`python -m fmsmap.lidarcheck --floors` checked the 23 floors the shaft check had
downgraded. Their walls are cross-correlated with the floors above and below. Three
floors line up at their placed position: CFA 4, DH E and WQ 2. They are recorded as
`floors_reviewed` and keep their tier.

The result: tier C fell from 128 floors (3,510 rooms, 42 buildings) to 92 floors (2,364
rooms, 31 buildings).

### Decisions

- **The remaining tier C floors are exported** (`min_tier` stays `C`). A tier C floor lies
  inside the correct building outline, and all of a building's floors share one
  transform. A wrong pose therefore turns the plan inside its outline. It does not move
  rooms to another building, break floor-to-floor links, or change indoor routes or left
  and right turns (a rotation keeps handedness). Dropping them would remove 2,364 rooms,
  including whole residence halls.
- **The eight unplaced buildings (21 floors) stay out.** None has a footprint to place
  it on. Placing one needs a new outline (for example, the Robotics Innovation Center
  once it is in OSM), added to `config/osm_footprints.json`.
- **Distances stay in metres.** Every dataset, old and new, stores metres, and the app's
  time estimate already assumes metres. The app's "ft" label is the error; it belongs in
  `NavCard.tsx` and `NavHeader.tsx`.
- **Positions are not moved by the wall check.** When a floor's walls line up better
  somewhere else, that spot was the true position for 48 of 53 test floors. One error in
  eleven is too many to move floors automatically, so DH F and TEP C keep their
  registration and stay tier C.

### Caveats

The 92 tier C floors that remain, by reason (39, 20, 19 and 14 floors):

| Reason | Buildings | What would settle them |
| --- | --- | --- |
| Orientation not separable: every floor has the same outline and the roof is symmetric, so neither lidar test can tell the ends apart | 407 South Craig, University Technology Development Center, Facilities Management Services, McGill House, Hamerschlag House, Boss House, Fairfax Apartments, 311 South Craig, Henry 4620, Highlands Apartments, 203 South Craig | A look at the building: which side the main entrance or a ground-floor room faces. Record it with `python -m fmsmap.decide`. |
| Duplex halves: one roof covers two houses, so the tests do not apply | Greek Quad 1, 2 and 6 (six houses) | The same, per house. |
| The drawing covers part of a larger building | Dithridge Street Garage, Melwood 477, PPG Place 6, Bakery Square 3, Mill 19, 88 Pine Street | Which part of the building CMU occupies. |
| Single floors whose shafts do not stack and whose walls do not line up decisively with their neighbours | 14 floors in Baker-Porter, Doherty, Cyert, Mellon Institute, Tepper, Forbes Beeler, WQED and Henry 4616, mostly mezzanines and basements (the shaft check also flags six floors of buildings in the rows above) | A check of each floor against the one above; the likely error is a few metres, not a turn. |

Other caveats:

- **Inferred connections are guesses.** On floors without a door layer (337 of 451),
  doorways are inferred from where spaces touch. Suites and decks also use inferred
  doors. Routes through them are plausible but not surveyed.
- **Stairs and elevators** are classifier-labelled on 669 spaces (82% accuracy held out
  by building). A mislabel can add or miss a floor link.
- **Corridor-network routes are about 10% longer than the shortest walk**, because they
  keep to the corridor's middle. This is by design; the shown length is the length
  walked along the drawn route.
- **3,031 rooms cannot be reached from outdoors** (21,409 of 24,440 can). By cause:
  - 1,449 in the 11 off-campus buildings, which have no outdoor network to join;
  - 1,049 closed spaces with no opening in the drawing, mostly shafts and pipe chases
    (median 1.5 m², 576 of them in Mellon Institute);
  - 131 on floors with no stair or elevator drawn (Porter Hall B, 311 and 205 South
    Craig, CC 3, and small penthouses). They are not linked because the only stacked
    spaces are offices, and a guessed stair would route people through them;
  - 381 in pockets whose door to the corridor is not in the drawing (Woodlawn A, CC 2,
    Donner B, Scaife A and B, and three units of Margaret Morrison Apartments A that face
    a courtyard the outdoor network does not reach), each with its own cause;
  - 21 corridor pieces with no graph node (mostly slivers under 6 m² that the corridor
    centreline does not pass through; none is a destination room).
