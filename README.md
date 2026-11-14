# CMU Maps Data Processing

This repository holds the S3 bucket data snapshot used to build CMU Maps datasets: raw FMS captures, processing workspaces, generated application data, and conversion assessments. The contents were copied from `maps/s3-data` into this repository's root, so paths here correspond directly to bucket object keys.

Application code and dataflow tooling live in the [CMU Maps repository](https://github.com/ScottyLabs/maps).

## Current status

**The new dataset currently contains only ANSYS Hall data. The main remaining task is to construct the full new dataset from the raw captures.**

`datasets/new` is an initial candidate with one building, five generated floors, 145 room/space pieces, and 34 POIs. Its indoor graph nodes are disconnected; the existing graph edges are outdoor only. It is not yet a complete campus navigation dataset. The dataset catalog currently selects `new` as its default.

`datasets/old` preserves the historical campus snapshot for reference, including 74 buildings and 130 floors. It also retains the original graph alongside the import version with five dangling neighbor references removed.

## Repository layout

| Path | Contents |
| --- | --- |
| [`captures/fms-20261106/`](captures/fms-20261106/) | Raw FMS acquisition snapshot: capture records, SVG drawings, layer catalogs, metadata, and integrity manifests. |
| [`captures/fms-20261106/fms-20261106-supplement/`](captures/fms-20261106/fms-20261106-supplement/) | Building, floor, and room reports; supplemental metadata; coverage and acquisition records. |
| [`datasets/catalog.json`](datasets/catalog.json) | Dataset descriptions, manifest locations, row counts, and default selection. |
| [`datasets/new/`](datasets/new/) | Generated ANSYS Hall candidate and its manifest. |
| [`datasets/old/`](datasets/old/) | Historical campus dataset, original graph, and correction provenance. |
| [`floorplans/`](floorplans/) | Current application-facing export, matching `datasets/new/floorplans` in this snapshot. |
| [`workspaces/ansys-v1/`](workspaces/ansys-v1/) | ANSYS capture, raw inputs, working state, and generated outputs. |
| [`analysis/`](analysis/) | Capture integrity audits, floor coverage reports, and the full conversion assessment. |

Generated application exports include `buildings.json`, `floorplans.json`, `placements.json`, `all-graph.json`, and, for the new dataset, `osm-pois.json`. Dataset manifests record object sizes, hashes, counts, and limitations.

## Raw capture coverage

The November 6, 2026 snapshot covers 550 distinct source building/floor pairs across 124 FMS building IDs:

- 490 floors have captured drawings.
- 49 floors returned access denied.
- 11 floors had no drawing available.

Supplemental reports contain 122 building records, 544 floor records, and 30,321 room records. These counts describe source availability; captured drawings still require conversion and review before they become usable map data.

See the [capture snapshot notes](captures/fms-20261106/fms-20261106-supplement/README.md) for acquisition details. Commands and tooling paths in those notes refer to the CMU Maps application checkout.

## Remaining work

Build out `datasets/new` from the full raw capture snapshot, using the ANSYS workspace as an initial reference:

1. Establish canonical building and floor identities, resolve duplicate captures, and map FMS identifiers to application building codes.
2. Normalize SVG geometry, transforms, units, and room boundaries while preserving source provenance.
3. Join room inventory to geometry and review room names, classifications, and unmatched records.
4. Align floorplans geographically and review building placements and alignment across floors.
5. Construct and verify indoor routes, stairs, elevators, entrances, and connections to the outdoor graph.
6. Validate the generated data against the application models and importers, resolve contract differences, and regenerate manifests and coverage reports before updating the application-facing export.

Keep denied and missing floors visible in coverage records. Preserve raw captures and record conversion exclusions and repairs rather than treating unavailable sources as completed coverage.

The [conversion assessment](analysis/conversion-assessment.md) documents the source audit, current ANSYS limitations, application contract issues, and detailed conversion requirements.
