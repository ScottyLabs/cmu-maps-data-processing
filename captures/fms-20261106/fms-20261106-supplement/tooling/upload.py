"""Upload only manifest-listed FMS source files; verify bytes before receipt."""
import hashlib
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from clients._s3_client import S3Client

root = Path('uploads/pipeline')
name = 'fms-20261106'
prefix = 'captures/' + name + '/'
s3 = S3Client()
objects = []
coverage = []
files = {}
for workspace in sorted(root.glob(name + '-*')):
    inventory = workspace / 'inventory.json'
    capture = workspace / 'capture.json'
    error = workspace / 'discovery-error.json'
    if error.exists():
        files[workspace.name + '/discovery-error.json'] = error
        coverage.append(json.loads(error.read_text()))
    if inventory.exists():
        files[workspace.name + '/inventory.json'] = inventory
        coverage.append(json.loads(inventory.read_text()))
    if capture.exists():
        files[workspace.name + '/capture.json'] = capture
        for floor in json.loads(capture.read_text())['floors']:
            for relative, digest in floor['artifacts'].items():
                path = (workspace / relative).resolve()
                if not path.is_relative_to(workspace.resolve()) or path.is_symlink():
                    raise ValueError('Unsafe artifact path')
                if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                    raise ValueError('Source checksum mismatch: ' + relative)
                files[workspace.name + '/' + relative] = path
supplement = root / (name + '-supplement')
if supplement.exists():
    for p in supplement.rglob('*'):
        if p.is_file() and p.suffix in {'.json', '.csv', '.svg', '.js', '.md', '.py'}:
            files[supplement.name + '/' + p.relative_to(supplement).as_posix()] = p
if not files or not coverage:
    raise ValueError('No discovered FMS capture to upload; finish login/discovery first')
if '--final' in sys.argv:
    final_coverage = json.loads((supplement / 'coverage.json').read_text())
    if final_coverage['unattempted_report_floors'] or final_coverage['unattempted_room_floors']:
        raise ValueError('Unattempted source floor records remain')
    metadata = json.loads((supplement / 'metadata-manifest.json').read_text())
    if len(metadata) != final_coverage['unique_floor_sources']:
        raise ValueError('Incomplete supplemental metadata coverage')
    for record in metadata:
        if record['status'] != 'captured':
            raise ValueError('Supplemental metadata request failed')
        for artifact in record['artifacts']:
            if hashlib.sha256((supplement / artifact['path']).read_bytes()).hexdigest() != artifact['sha256']:
                raise ValueError('Supplemental metadata checksum mismatch')
def upload_one(item):
    relative, path = item
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    key = prefix + relative
    kind = 'image/svg+xml' if path.suffix == '.svg' else 'application/json' if path.suffix == '.json' else 'text/plain'
    existing = None
    try:
        existing = s3.client.stat_object(s3.bucket_name, key)
    except Exception as e:
        if getattr(e, 'code', None) not in {'NoSuchKey', 'NoSuchObject'}:
            raise
    if existing is None or existing.metadata.get('x-amz-meta-sha256') != digest:
        s3.client.put_object(s3.bucket_name, key, BytesIO(data), len(data), content_type=kind, metadata={'sha256': digest})
    response = s3.client.get_object(s3.bucket_name, key)
    try:
        actual = hashlib.sha256(response.read()).hexdigest()
    finally:
        response.close()
        response.release_conn()
    if actual != digest:
        raise ValueError('Remote checksum mismatch: ' + key)
    return {'key': key, 'bytes': len(data), 'sha256': digest}

with ThreadPoolExecutor(max_workers=8) as pool:
    futures = [pool.submit(upload_one, item) for item in sorted(files.items())]
    for index, future in enumerate(as_completed(futures), 1):
        objects.append(future.result())
        if index % 100 == 0:
            print(f'Verified {index}/{len(files)} objects', flush=True)
objects.sort(key=lambda item: item['key'])
report = {'acquisition_finished': '--final' in sys.argv, 'version': 1, 'snapshot': name, 'uploaded_at': datetime.now(timezone.utc).isoformat(), 'bucket': s3.bucket_name, 'prefix': prefix, 'scope': 'All sites/buildings exposed by authenticated FMS navigation; missing/failed sources explicitly retained', 'coverage': coverage, 'objects': objects}
data = (json.dumps(report, indent=2) + '\n').encode()
s3.client.put_object(s3.bucket_name, prefix + 'manifest.json', BytesIO(data), len(data), content_type='application/json')
response = s3.client.get_object(s3.bucket_name, prefix + 'manifest.json')
try:
    assert response.read() == data
finally:
    response.close()
    response.release_conn()
receipt = Path('uploads/storage-transfers') / name / 'receipt.json'
receipt.parent.mkdir(parents=True, exist_ok=True)
receipt.write_bytes(data)
print(json.dumps({'objects': len(objects), 'bytes': sum(o['bytes'] for o in objects), 'manifest': prefix + 'manifest.json', 'receipt': str(receipt)}, indent=2))
