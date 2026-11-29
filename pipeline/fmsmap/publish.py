"""Publish datasets/new to the CMU Maps S3 bucket (app-facing floorplans/* included).

Backs up every key it will replace under backups/<date>-<label>/ first, uploads, then
re-downloads each object and checks its SHA-256. Credentials come from the
TEMP_DEV_S3_* environment variables (ScottyLabs vault, maps/dev, TEMP_DEV_S3).

    python -m fmsmap.publish <backup label>
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime, timezone

import boto3
from botocore.config import Config

from .common import OUT, write_json

FILES = ["all-graph.json", "buildings.json", "floorplans.json", "osm-pois.json", "placements.json"]


def client():
    return boto3.client("s3", endpoint_url=os.environ["TEMP_DEV_S3_ENDPOINT"],
                        aws_access_key_id=os.environ["TEMP_DEV_S3_ACCESS_KEY"],
                        aws_secret_access_key=os.environ["TEMP_DEV_S3_SECRET_KEY"],
                        region_name=os.environ.get("TEMP_DEV_S3_REGION") or "auto",
                        config=Config(s3={"addressing_style": "path"}))


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def main(label):
    s3, bucket = client(), os.environ["TEMP_DEV_S3_BUCKET"]
    now = datetime.now(timezone.utc)
    backup = f"backups/{now:%Y-%m-%d}-{label}/"

    # 1. back up every object this publish replaces (server-side copies; nothing deleted)
    replaced = ([f"floorplans/{f}" for f in FILES] + [f"datasets/new/floorplans/{f}" for f in FILES]
                + ["datasets/new/manifest.json", "datasets/catalog.json"])
    existing = {o["Key"] for p in ("floorplans/", "datasets/")
                for o in s3.list_objects_v2(Bucket=bucket, Prefix=p).get("Contents", [])}
    to_backup = [k for k in replaced if k in existing]
    for k in to_backup:
        s3.copy_object(Bucket=bucket, Key=backup + k, CopySource={"Bucket": bucket, "Key": k})
    for k in to_backup:   # verify each backup byte-for-byte
        a = s3.get_object(Bucket=bucket, Key=k)["Body"].read()
        b = s3.get_object(Bucket=bucket, Key=backup + k)["Body"].read()
        if sha(a) != sha(b):
            raise SystemExit(f"backup mismatch for {k}; nothing was published")
    print(f"backed up and verified {len(to_backup)} objects under {backup}")

    # 2. build the upload set
    manifest = json.loads((OUT / "manifest.json").read_text())
    manifest["uploaded_at"] = now.isoformat()
    write_json(OUT / "manifest.json", manifest)
    blobs = {}
    for f in FILES:
        data = (OUT / "floorplans" / f).read_bytes()
        blobs[f"datasets/new/floorplans/{f}"] = data
        blobs[f"floorplans/{f}"] = data
    blobs["datasets/new/manifest.json"] = (OUT / "manifest.json").read_bytes()
    for sub in ("reports", "provenance"):
        for p in sorted((OUT / sub).glob("*.json")):
            blobs[f"datasets/new/{sub}/{p.name}"] = p.read_bytes()
    cat = json.loads(s3.get_object(Bucket=bucket, Key="datasets/catalog.json")["Body"].read())
    m = blobs["datasets/new/manifest.json"]
    cat["datasets"]["new"] = {"description": manifest["description"], "has_pois": True,
                              "manifest": "datasets/new/manifest.json", "rows": manifest["rows"],
                              "sha256": sha(m), "size": len(m)}
    cat["default"] = "new"
    cat["updated_at"] = now.isoformat()
    blobs["datasets/catalog.json"] = (json.dumps(cat, indent=1, sort_keys=True) + "\n").encode()

    # 3. upload, dataset files first and the app-facing keys last
    order = sorted(blobs, key=lambda k: (k.startswith("floorplans/"), k == "datasets/catalog.json", k))
    for k in order:
        s3.put_object(Bucket=bucket, Key=k, Body=blobs[k], ContentType="application/json")

    # 4. verify
    bad = [k for k in order if sha(s3.get_object(Bucket=bucket, Key=k)["Body"].read()) != sha(blobs[k])]
    print(f"uploaded {len(order)} objects; verification failures: {bad}")
    return {"published_at": now.isoformat(), "bucket": bucket, "backup_prefix": backup,
            "backed_up": to_backup, "objects": {k: sha(blobs[k]) for k in order}, "verified": not bad,
            "rollback": f"copy each key under {backup} back to its original key"}


if __name__ == "__main__":
    rec = main(sys.argv[1] if len(sys.argv) > 1 else "previous")
    write_json(OUT / "published.json", rec)
    sys.exit(0 if rec["verified"] else 1)
