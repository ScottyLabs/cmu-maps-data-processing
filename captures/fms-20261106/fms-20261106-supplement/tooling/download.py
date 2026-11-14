"""Download this FMS snapshot with the repository's configured S3 client."""
import argparse
import hashlib
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from clients._s3_client import S3Client

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--destination', type=Path, required=True)
args = parser.parse_args()
root = args.destination.resolve()
root.mkdir(parents=True, exist_ok=True)
s3 = S3Client()
prefix = 'captures/fms-20261106/'

def fetch(key):
    response = s3.client.get_object(s3.bucket_name, key)
    try:
        return response.read()
    finally:
        response.close()
        response.release_conn()

manifest = json.loads(fetch(prefix + 'manifest.json'))

def download(item):
    key = item['key']
    if not key.startswith(prefix):
        raise ValueError('Unexpected object prefix')
    path = (root / key[len(prefix):]).resolve()
    if not path.is_relative_to(root):
        raise ValueError('Unsafe object path')
    if path.exists():
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() == item['sha256']:
            return
        raise ValueError('Existing local file differs: ' + str(path))
    data = fetch(key)
    if len(data) != item['bytes'] or hashlib.sha256(data).hexdigest() != item['sha256']:
        raise ValueError('Download checksum mismatch: ' + key)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        out.write(data)
    temporary.replace(path)

with ThreadPoolExecutor(max_workers=8) as pool:
    list(pool.map(download, manifest['objects']))
print(f"Verified {len(manifest['objects'])} downloaded objects under {root}")
