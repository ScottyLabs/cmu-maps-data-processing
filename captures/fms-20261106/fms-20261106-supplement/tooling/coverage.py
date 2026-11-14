import hashlib
import json
from collections import Counter
from pathlib import Path
from scraper.fms.capture import CaptureManifest, verified_floor
root=Path('uploads/pipeline')
supplement=root/'fms-20261106-supplement'
floors={}
workspaces=[]
for p in sorted(root.glob('fms-20261106-*/capture.json')):
    capture=CaptureManifest.model_validate_json(p.read_bytes())
    workspaces.append(p.parent.name)
    for f in capture.floors:
        if f.status=='captured' and not verified_floor(p.parent,f):
            raise ValueError('Unverified captured floor: '+str(p))
        key=(capture.selection.site,f.source.fms_id,f.source.level)
        item={'site':key[0],'building_id':key[1],'floor':key[2],'status':f.status,'workspace':p.parent.name,'error':f.error,'warnings':f.warnings,'artifacts':len(f.artifacts)}
        if key not in floors or item['status']=='captured':
            floors[key]=item
reports={}
for p in sorted((supplement/'reports').glob('*-manifest.json')):
    report=json.loads(p.read_text())
    if not report['complete']:
        raise ValueError('Incomplete report '+str(p))
    rows=[]
    for page in report['pages']:
        name=p.name.removesuffix('-manifest.json')
        rows.extend(json.loads((p.parent/f'{name}-page-{page["index"]:04d}.json').read_text())['records'])
    if len(rows)!=report['expected_records']:
        raise ValueError('Report row count mismatch')
    source_ids = [r['source_auto_key'] for r in rows]
    if len(set(source_ids)) != len(source_ids):
        raise ValueError('Duplicate report source IDs: '+name)
    reports[name]={'records':len(rows),'pages':len(report['pages']),'unique_source_ids':len(set(source_ids))}
known_pairs={(x['building_id'],x['floor']) for x in floors.values()}
floor_report=[]
for p in sorted((supplement/'reports').glob('floors-page-*.json')):
    floor_report.extend(json.loads(p.read_text())['records'])
unattempted=[r for r in floor_report if (r['Building'],r['Floor']) not in known_pairs]
room_pairs=set()
for p in sorted((supplement/'reports').glob('rooms-page-*.json')):
    room_pairs.update((r['Building Code'],r['Floor']) for r in json.loads(p.read_text())['records'])
unattempted_rooms=sorted(room_pairs-known_pairs)
report={'snapshot':'fms-20261106','reports':reports,'workspaces':len(workspaces),'unique_floor_sources':len(floors),'floor_status':dict(Counter(f['status'] for f in floors.values())),'unattempted_room_floors':unattempted_rooms,'unattempted_report_floors':unattempted,'unique_building_sources':len({f['building_id'] for f in floors.values()}),'floors':list(floors.values()),'note':'Captured means verified default drawing and required metadata; optional layer omissions/failures remain in warnings. UNASSIGNED means no site association in Building Details report. Authentication is excluded.'}
(supplement/'coverage.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps({k:v for k,v in report.items() if k!='floors'},indent=2))
