# Converting the full FMS capture to datasets/new

Assessment date: 2026-11-14. Inputs are the local snapshot under
`captures/fms-20261106`, the ANSYS workspace, `datasets/new`, and the current
repository's dataflow models/importers. This is an offline source and contract
assessment, not a completed geometry conversion or a certified navigation map.

## Verified source inventory

- All 6,984 objects listed by the capture manifest passed byte-size and SHA-256
  checks. The manifest itself is an additional file.
- All 4,737 saved SVGs parsed as XML. All capture JSON files were also parsed;
  machine-readable counts are in `capture-audit.json`.
- There are 137 capture records, representing 124 building IDs and 550 distinct
  `(site, FMS building ID, floor)` sources. A simple capture-record sum gives 551
  floor entries because NY / 302 / 12 appears twice.
- Unique floor availability: 490 captured, 49 access denied, 11 no drawing.
  Captured geometry spans 107 building IDs. These are source building IDs, not
  necessarily the same building subdivisions used by the application.
- Supplemental reports contain 122 building records, 544 floor records, and
  30,321 room records. All expected pages, record totals, and unique source auto
  keys were verified: 1 building page, 2 floor pages, 61 room pages.
- All 490 captured floors contain FMS_SELECT selection geometry. Across these
  floors there are 26,210 selection shape elements and 26,162 distinct handles
  summed per floor. Neither number is a verified physical room count.
- Room inventory distribution: 27,148 records on captured floors, 3,086 on
  denied floors, 87 on floors without drawings.

| Site | Captured floors | Denied | No drawing |
| --- | ---: | ---: | ---: |
| MAIN | 267 | 8 | 5 |
| MAIN-RES | 186 | 14 | 2 |
| PGH | 30 | 8 | 2 |
| NY | 1 | 0 | 0 |
| DC | 0 | 2 | 0 |
| PA | 0 | 1 | 0 |
| SEI | 0 | 12 | 2 |
| UNASSIGNED | 6 | 4 | 0 |

UNASSIGNED is an unresolved site association, not an actual FMS site. Four room
report building IDs (165, 176, 306, 309) lack a Building Details record. Metadata
manifest status `captured` means the metadata response was saved; it does not
mean the floor drawing was available. Use floor capture status and the coverage
report for availability.

## Existing target and its limits

The five target files are buildings.json, floorplans.json, placements.json,
all-graph.json, and osm-pois.json, with a dataset manifest describing objects,
hashes, row counts, and limitations. The current top-level floorplans files are
byte-identical to datasets/new/floorplans.

The ANSYS candidate has five generated floors, 145 space pieces, 1,155 graph
nodes, 2,114 directed neighbor records, and 34 POIs. All 145 room types are empty;
47 room names are empty. Its 145 indoor nodes have no neighbors. The graph edges
are outdoor only. Floor D is captured but excluded from generated output pending
alignment. Matching this candidate's file shape is a smaller goal than producing
a complete, named, navigable campus map.

Current Pydantic validation passes for the candidate floorplans, placements and
graph. Building validation fails: AN.osmId is null but the model requires a string,
and hitbox is present although the model forbids that extra field. The building
importer nevertheless reads hitbox. Establish one consistent producer/model/
importer contract before scaling output. The importers currently read fixed
floorplans/* S3 keys; datasets/new/* is not automatically selected by that code.

## Required conversion work

### 1. Canonical identities and coverage

Merge capture fragments by source identity and resolve the duplicate NY drawing
by hashes/provenance. Keep FMS IDs as strings with leading zeroes. Build a reviewed
crosswalk from source site/building IDs to application building codes. Building
report abbreviations provide useful seeds, not authoritative unique keys: ROS
is shared by four buildings and GQ by twelve. FMS building 003 combines
Baker-Porter Hall while the historical application separates Baker and Porter.
Do not silently combine or split geography based only on an abbreviation.

Retain source keys, source paths, hashes, capture timestamps and exclusion reasons
in a sidecar or intermediate model. The five application files cannot express
all acquisition and review state. Preserve denied and missing floor records in
the coverage manifest rather than fabricating geometry.

### 2. Normalize SVG geometry in local metric coordinates

Use FMS_SELECT and the declared A-AREA boundary role as candidates, and avoid
counting repeated rendered/definition geometry as additional spaces. Support
defs/use references, nested transforms, drawing translation/y-axis conventions,
multi-part paths, closure, and arc flattening. Saved drawings contain M/L/A/Z
path commands, use references and many transforms. Preserve CAD source handles
without assuming a handle is an inventory room ID or that one path is one room.

All successfully captured floors report areaUnit SF and isRevit false. Use the
floor physical bounds and drawing viewbox to derive and verify the coordinate
mapping; area units alone do not establish SVG pixel scale. Check invalid rings,
self intersections, holes, duplicates, tiny slivers, overlap and area consistency.
Keep repairs and exclusions auditable. Produce deterministic identifiers and
stable output ordering.

### 3. Join room inventory and classify spaces

The full capture already has the inventory that the older ANSYS workspace lacks.
Room reports contain Building Code, Floor, Room #, Room Name, area, FICM use code,
use description, philanthropic name, and stable source_auto_key/source_primary_key.
No duplicate (building, floor, room number) report keys were found.

On captured floors, 19,747 of 27,148 inventory room numbers occur exactly in
default SVG text. Adding the captured RMNO layer increases this to 25,658
(94.5%); 1,490 are unmatched by this simple test. Five captured floors have no
text in either source. This test only establishes string presence on the same
floor, not polygon ownership. Spatial containment, leader-line handling,
ambiguous labels, and multi-piece room grouping still need implementation and
review. Other annotation layers may improve coverage.

Join by source building/floor plus verified room labels or authoritative mapping
if recovered. Do not equate CAD handles with inventory auto keys. Compare source
areas to normalized geometry as a diagnostic. Map FICM codes/descriptions into
the application's RoomTypes and keep unmapped cases explicit. Examples include
Public Corridor -> Corridor, Public Rest Room -> Restroom, Stairway -> Stairs;
review policy-sensitive categories such as operational space, shafts, inactive
areas, and private residential rooms. Geometry and reports need not agree 1:1.

### 4. Georeference buildings and align floors

Buildings need geographic footprints, labels, defaults and application identities;
each exported floor needs center, pdfCenter, rotation and scale. The raw reports
provide addresses and names, not verified geographic control points. Acquire or
review footprints and anchors from existing map data, GIS/OSM or manual controls.
Reuse historical placements only after proving source-coordinate compatibility.

Align each floor into a common building frame with distributed shared features,
then georeference the building using known controls. Review scale, orientation,
residual error, outline fit and cross-floor shaft/stair alignment. The ANSYS D
exclusion shows why copying one placement blindly across a building is unsafe.
The NY site and other off-campus properties also require their own geographic
coverage; the existing Pittsburgh outdoor graph cannot cover all sites.

### 5. Build navigation separately from polygons

The raw captures are not routing graphs. Infer walkable interiors and verified
portals, generate corridor/interior nodes, join rooms through real doorways,
connect stairs/elevators/ramps across floors, and join entrances to outdoor paths.
Check segment containment and wall crossings; shared polygon boundaries or nearby
centroids do not prove a passage exists. Accessible and restricted routes need
reviewed classification and connectivity rather than guesses.

Downloaded layer filenames include wall variants on 121 captured floors, door
variants on 118, stair variants on 118, and elevator variants on 64. These counts
describe saved layer files, not guaranteed useful geometry, and other floors may
encode features under other names or default geometry. Inventory all catalogs
before declaring information absent; reacquire layers or review manually where
needed. The snapshot README records one rejected malformed optional layer for
building 280 / L; retained SVGs all parse, but optional acquisition gaps remain.

The repository has graph-building prototypes under apps/dataflow/src/generator;
they expect separate prepared floor/neighbor inputs and do not constitute the
full raw-capture conversion pipeline. Adapt only after checking coordinate units,
input polygon layout, real door connectivity and output schema. The snapshot
README references scripts/dev/pipeline.sh normalize, but that script and a full
normalizer are absent from this checkout. Recover the matching implementation
or implement normalization here.

### 6. POIs, export and acceptance gates

FMS room classifications can support reviewed restroom POIs, but the capture is
not a complete inventory of printers, AEDs, fountains or outdoor amenities.
Merge appropriately scoped OSM/other verified POIs and retain provenance.

Export the five files and immutable manifest to a separate candidate directory.
Validate schema plus cross-file integrity: building/floor references, room/node
references, graph neighbor existence, valid numeric distances, geographic bounds,
polygon validity and POI associations. Confirm default floors exist, names and
types meet coverage targets, and source exclusions are disclosed. Test representative
same-floor, cross-floor, entrance/outdoor and accessible routes, and inspect floor
overlays. Use a disposable database for import checks: the current populate entry
point drops tables before loading them. No production import is needed for this
assessment.

## Suggested delivery sequence

1. Recover/implement offline normalization and canonical source identities;
   reconcile the target schema; generate per-floor quality reports for all sources.
2. Join all room reports and classify spaces, retaining unresolved matches.
3. Calibrate buildings/floors in reviewable batches. Start with ANSYS and a few
   contrasting buildings, then expand to the 490 available floors.
4. Export a map/search candidate with explicit routing limitations.
5. Add and verify indoor, vertical and outdoor connections for a navigation release.
6. Resolve access/site/absent-drawing gaps separately. The existing snapshot alone
   cannot produce geometry for the 60 unavailable sources.

The greatest review burden is geographic alignment and semantic/topological
verification. Parsing and emitting JSON are comparatively straightforward.
