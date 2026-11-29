# CMU Maps Data Processing

This repository stores the source material and generated datasets used to build CMU Maps. It brings together raw building drawings and room records from CMU’s FMS system, an initial ANSYS Hall processing workspace, a historical campus dataset, and reports describing the work needed to produce a new dataset.

**The main task remaining is to construct the full new dataset from the raw captures. The new dataset currently contains only ANSYS Hall building and floor data.** Collecting the source material is largely complete for the available drawings; converting it into geographically aligned, searchable, and navigable map data is still in progress.

[`pipeline/`](pipeline/README.md) builds the full campus dataset from the FMS capture: `cd pipeline && python -m fmsmap` writes it to `datasets/new/`. Its README describes every stage and the navigation-graph algorithm.

The directory structure follows the S3 bucket’s object paths. These files were originally stored under `maps/s3-data`; that directory’s contents now live at this repository’s root. Application code and dataflow tooling live separately in the [CMU Maps repository](https://github.com/ScottyLabs/maps).

## How the data fits together

There are three stages to understand when working in this repository:

1. **Raw captures** preserve what FMS returned: SVG drawings, drawing layers, building and floor metadata, and room inventory reports. They are the source for future processing.
2. **Processing workspaces** hold intermediate work, such as extracted geometry, floor alignment, and generated results. `workspaces/ansys-v1` is the existing ANSYS example.
3. **Generated datasets** contain JSON exports in the format consumed by CMU Maps. `datasets/new` is the ANSYS candidate being developed; `datasets/old` is the historical campus snapshot retained for reference.

The top-level `floorplans/` directory contains the application-facing export. In this snapshot, its files match `datasets/new/floorplans/`. The application importers inspected in the [conversion assessment](analysis/conversion-assessment.md) read the fixed `floorplans/*` S3 paths. Although `datasets/catalog.json` names `new` as the default dataset, changing the catalog alone does not change those importer paths.

## What is available today

### New dataset: an ANSYS Hall starting point

[`datasets/new/`](datasets/new/) contains one building, five generated floors, 145 room/space pieces, and 34 points of interest (POIs). It demonstrates the output format and provides a starting point for expanding the pipeline.

It still needs substantial work before it can support complete indoor navigation. The 145 indoor graph nodes have no connections; the existing graph edges are outdoor only. Room classifications are empty, and 47 room names are empty. ANSYS floor D was captured but excluded from the generated output pending alignment.

There are also known differences between the generated building data and the application’s validation model. Those contracts need to be reconciled before applying the same export process across other buildings. Details are recorded in the [conversion assessment](analysis/conversion-assessment.md).

### Historical dataset: a reference for the previous map

[`datasets/old/`](datasets/old/) contains the historical campus snapshot: 74 buildings, 130 floors, and 9,779 rooms. It can help with comparison and investigation, but its placements and identities need review before reuse with the new drawings.

The original graph is preserved under `datasets/old/original/`. The import version removes five dangling neighbor references, with the corrections recorded in the dataset manifest. No historical POI source was supplied.

### Raw captures: broader coverage awaiting conversion

[`captures/fms-20261106/`](captures/fms-20261106/) holds the November 6, 2026 FMS snapshot. Across 124 source building IDs, it records 550 distinct building/floor sources:

| Drawing availability | Floors |
| --- | ---: |
| Drawing captured | 490 |
| Access denied | 49 |
| No drawing available | 11 |
| **Total** | **550** |

The supplemental inventory contains 122 building records, 544 floor records, and 30,321 room records. These reports and the drawing captures cover related but different source inventories, so their totals do not match exactly. FMS building IDs also do not always correspond directly to the building subdivisions used by CMU Maps.

A captured drawing provides geometry and annotations to process. It does not by itself establish correct room identities, geographic placement, or walkable routes. The 60 denied or missing drawing sources remain coverage gaps; the existing snapshot cannot supply their geometry.

The [capture notes](captures/fms-20261106/fms-20261106-supplement/README.md) explain acquisition and source coverage. The [conversion assessment](analysis/conversion-assessment.md), dated November 14, 2026, records the integrity checks and conversion findings. Commands and application paths in these documents refer to the CMU Maps checkout or the acquisition environment; they should not be assumed to exist in this data repository.

## Where to find things

| Path | Purpose |
| --- | --- |
| [`captures/fms-20261106/`](captures/fms-20261106/) | Raw capture records and their SVG drawings, layer catalogs, metadata, and integrity manifests. Start here for source drawing data. |
| [`captures/fms-20261106/fms-20261106-supplement/`](captures/fms-20261106/fms-20261106-supplement/) | Building, floor, and room reports, plus supplemental metadata and coverage records. Use these to enrich geometry and understand acquisition gaps. |
| [`workspaces/ansys-v1/`](workspaces/ansys-v1/) | ANSYS capture inputs, working state, and generated outputs. Use this to inspect the existing processing example. |
| [`datasets/catalog.json`](datasets/catalog.json) | Dataset descriptions, manifest paths, row counts, and default selection. |
| [`datasets/new/`](datasets/new/) | Generated ANSYS candidate and its manifest. This is the dataset to expand. |
| [`datasets/old/`](datasets/old/) | Historical campus exports and graph correction provenance. |
| [`floorplans/`](floorplans/) | Application-facing export at the bucket paths used by the inspected importers. |
| [`analysis/`](analysis/) | Conversion assessment, machine-readable audits, and floor coverage reports, including `capture-floors.csv`. |

Each dataset manifest records its exported objects, byte sizes, hashes, row counts, and applicable limitations. The generated application files serve different purposes:

| File | Role |
| --- | --- |
| `buildings.json` | Building identities and map metadata. |
| `floorplans.json` | Floor geometry and room/space data. |
| `placements.json` | Placement, scale, and rotation information for positioning floors on the map. |
| `all-graph.json` | Navigation nodes and their connections. |
| `osm-pois.json` | Supplemental points of interest; present in the new dataset. |

## Remaining work: build the full new dataset

The next stage is to turn the available raw captures into a consistent dataset across buildings. The work should proceed in reviewable batches, beginning with ANSYS and a few contrasting buildings before expanding to all 490 available floors.

### 1. Establish identities and extract reliable geometry

Combine capture fragments by source site, building, and floor; resolve duplicates; and map FMS building IDs to application building codes. Preserve leading zeroes in source IDs and keep a record of where each generated object came from.

Normalize the SVG drawings into consistent coordinates, handling transforms, units, repeated geometry, and multipart room boundaries. Check for invalid shapes and overlaps, and record repairs or exclusions. The ANSYS workspace is a useful reference, but the complete conversion pipeline still needs to be recovered or implemented and checked against the broader capture set.

### 2. Turn geometry into meaningful rooms

Join the building, floor, and room reports to the extracted shapes. Use verified room labels and source identities to assign names and classifications, while retaining ambiguous or unmatched cases for review. A drawing shape or CAD handle should not be assumed to represent exactly one inventory room.

This stage should produce floor data that can support useful display and search, with explicit reports of missing names, unresolved matches, and coverage gaps.

### 3. Place buildings and align their floors

Establish geographic controls for each building, then verify scale, rotation, and alignment across floors. Stairwells, elevators, and other shared features should line up. Historical placements can help only after their coordinate compatibility has been checked against the new source drawings.

### 4. Build and verify navigation

Create walkable connections through corridors and actual doorways, connect stairs and elevators across floors, and join building entrances to outdoor paths. Nearby room shapes do not establish that a route exists between them.

Review accessible and restricted routes, check for wall crossings and disconnected areas, and test representative same-floor, cross-floor, and indoor-to-outdoor journeys. A map and search candidate can be delivered before routing is complete, provided its routing limitations remain explicit.

### 5. Validate and publish a reviewed export

Reconcile the generator, application models, and importers. Validate geometry, building/floor references, room and graph associations, neighbor references, and POIs. Review floor overlays and test imports in a disposable database.

Generate the candidate exports with updated manifests and quality reports. Update the application-facing `floorplans/` files only after reviewing the candidate. Retain raw captures, source provenance, unresolved issues, and denied or missing floors so that published coverage is clear.

For the detailed requirements, known contract issues, and suggested delivery sequence, continue with [Converting the full FMS capture to datasets/new](analysis/conversion-assessment.md).
