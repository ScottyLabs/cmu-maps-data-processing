"""Supplement existing shared capture output with exact floor metadata responses."""
import hashlib
import json
from pathlib import Path
from scraper.fms.capture import BASE_URL, _get_json

ROOT = Path('uploads/pipeline')
SUPPLEMENT = ROOT / 'fms-20261106-supplement'
SUPPLEMENT.mkdir(parents=True, exist_ok=True)

def save_json(relative, data):
    path = SUPPLEMENT / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (json.dumps(data, indent=2) + '\n').encode()
    path.write_bytes(content)
    return {'path': relative, 'sha256': hashlib.sha256(content).hexdigest(), 'bytes': len(content)}

def supplement_floors(session):
    results = []
    cache_path = SUPPLEMENT / 'metadata-manifest.json'
    previous = json.loads(cache_path.read_text()) if cache_path.exists() else []
    cached = {(r['site'],r['source']['fms_id'],r['source']['level']):r for r in previous}
    for path in sorted(ROOT.glob('fms-20261106-*/capture.json')):
        capture = json.loads(path.read_text())
        for floor in capture['floors']:
            source = floor['source']
            target = f"metadata/{capture['selection']['site']}/{source['fms_id']}/{source['level']}"
            saved = cached.get((capture['selection']['site'], source['fms_id'], source['level']))
            if saved and saved.get('status') == 'captured' and all(hashlib.sha256((SUPPLEMENT / a['path']).read_bytes()).hexdigest() == a['sha256'] for a in saved['artifacts']):
                results.append(saved)
                continue
            record = {'source': source, 'site': capture['selection']['site'], 'artifacts': []}
            try:
                info = _get_json(session, 'getFloorInfo.ashx', {'Bldgcode': source['fms_id'], 'Floorcode': source['level'], 'QueryId': '_INITIAL', 'rmid': '', 'isReload': 'true'})
                record['artifacts'].append(save_json(target + '/floor-info.json', info))
                if floor.get('metadata'):
                    metadata = floor['metadata']
                    params = {'floorId': metadata['floorId'], 'svgFile': metadata['svgFile'], 'isRevit': str(metadata['isRevit']).lower()}
                    layers = _get_json(session, 'getDefaultLayers.ashx', params)
                    record['artifacts'].append(save_json(target + '/default-layers.json', layers))
                record['status'] = 'captured'
            except Exception as e:
                record['status'] = 'failed'
                record['error'] = type(e).__name__
            results.append(record)
            print(f"Metadata {source['building']}/{source['level']}: {record['status']}", flush=True)
            save_json('metadata-manifest.json', results)
    results = list({(r['site'], r['source']['fms_id'], r['source']['level']): r for r in results}.values())
    save_json('metadata-manifest.json', results)
    return results
