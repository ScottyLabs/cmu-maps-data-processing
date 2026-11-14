# FMS source snapshot — November 6, 2026

This acquisition snapshot is for the Maps team to reuse without another CMU login.
It contains raw source material, not a generated application dataset. The existing
`datasets/old`, `datasets/new`, Ansys workspace and active database are separate.

## Source coverage

The authenticated navigation exposed MAIN, MAIN-RES, SEI, PGH, DC, NY and PA.
Building Details returned 122 records, Floor Details returned 544 records, and
Room Details returned 30,321 records. All report pages were captured with explicit
page-index and total-count checks. Mapping fields and stable `auto_key` /
`PRIMARY_KEY` identifiers are retained; login state and personnel assignments are
excluded. The original source keys are stored as `source_auto_key` and
`source_primary_key` alongside the displayed fields.

Discovery combined actual navigation with the building/floor and room reports.
The union contains 550 distinct building/floor pairs across 124 building IDs:

- 490 floors have verified default SVGs, required drawing metadata and available
  supplemental layers.
- 49 floors explicitly returned access denied for this account.
- 11 floors explicitly returned no drawing.

These figures describe source availability, not a complete campus navigation
network. A captured default drawing can still have optional-layer warnings. One
`ARCH|G-ANNO-DIMS` response for building 280, floor L was malformed; it was rejected
and the remaining layers were collected. Empty optional SVG groups are recorded
as warnings. Missing/denied sources are retained rather than silently omitted.

Some report-listed building IDs have no matching Building Details record. Their
site is explicitly `UNASSIGNED`; this is an unknown association, not an FMS site.
SEI, DC and PA navigation failed, but their report-listed floors were still
attempted through the ordinary capture engine. The source denials remain visible.

## Shared location and contents

Bucket: `categorized-lockerbox-v9qy6t`, endpoint `https://t3.storageapi.dev`.
Snapshot prefix: `captures/fms-20261106/`.
The snapshot's `manifest.json` lists every object, byte size and SHA-256. The final
receipt is written after uploaded bytes are downloaded and checked.

The prefix contains ordinary building workspaces (`capture.json` plus only its
manifest-listed raw artifacts), site inventories/discovery errors, and
`fms-20261106-supplement/`:

- `reports/`: complete room, building and floor pages and pagination manifests.
- `metadata/`: full floor-info and default-layer metadata responses, including
  explicit drawing availability and access results.
- `metadata-manifest.json`: source identities and supplemental artifact hashes.
- `coverage.json`: combined coverage, failures, warnings and unattempted-record checks.
- `report-*-capture.json`: report-based discovery provenance.
- `tooling/`: acquisition/transfer helper sources, without authentication state.

Boundary/tag layer roles, physical bounds, drawing units, source filenames,
CAD/Revit flags, source layer catalogs, SVG viewboxes and supplemental geometry
remain available through the original capture contract. Architectural layers
include actual wall, door, stair and elevator geometry where FMS returned it;
their presence alone does not establish reviewed walkable connectivity.

## Download and reuse

Fetch the usual `TEMP_DEV_S3` credentials using the native setup. From the repo
root, download into a fresh directory; the helper refuses to overwrite different
local files and checks every downloaded size and SHA-256:

```sh
devenv shell -- bash -c 'PYTHONPATH=apps/dataflow/src uv run --project apps/dataflow --locked --only-group populate python scripts/dev/fms-download.py --snapshot fms-20261106 --destination uploads/shared/fms-20261106'
```

The downloader reads the completion manifest, not a bucket listing. Dataset
credentials are read from ignored `apps/dataflow/.env` by the existing S3 client.
No FMS browser session is needed. See [storage setup](Data-Storage.md).

For example, normalize the downloaded Ansys capture using the shared pipeline:

```sh
devenv shell -- bash scripts/dev/pipeline.sh normalize --workspace uploads/shared/fms-20261106/fms-20261106-main-fms-116
```

The fresh local Ansys capture passed offline reuse and normalization: six floors,
165 source-space pieces and 115 unambiguous names. Placement, room-inventory joins,
classification review and route generation remain separate pipeline work.

## Validation and recovery

The scraper changes passed 10 capture/site tests and Python lint in devenv.
`bun run sync` and `bun run check` passed. Invalid default drawings still fail;
invalid optional drawings are never saved as SVGs and remain explicit warnings.

All raw datasets, transfer receipts and operational scripts remain under ignored
`uploads/`. The local receipt is
`uploads/storage-transfers/fms-20261106/receipt.json`. Reuse that or the hosted
manifest to verify recovery. The hosted manifest's `acquisition_finished` field
indicates that collection and final verification finished; it does not mean every
source drawing exists or that the account has access to denied floors.
