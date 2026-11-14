"""Capture report-listed floors absent from graphical navigation; never guess IDs."""
import json
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlencode
from scraper.fms.capture import BASE_URL
exec(Path('uploads/fms-tools/repair.py').read_text())

SITE_CODES = {'00_Main Campus - Excludes Residences':'MAIN','01_Main Campus - Residence Halls':'MAIN-RES','03_SEI':'SEI','04_Pittsburgh Area':'PGH','District of Columbia':'DC','Pennsylvania':'PA','New York':'NY'}

def capture_report_floors(session, buildings, floors, source_kind="floors"):
    root = Path('uploads/pipeline')
    known = set()
    for path in root.glob('fms-20261106-*/capture.json'):
        saved = capture.CaptureManifest.model_validate_json(path.read_bytes())
        known.update((saved.selection.site,f.source.fms_id,f.source.level) for f in saved.floors)
    identities = {b['Building Code']:b for b in buildings}
    missing = defaultdict(list)
    for row in floors:
        identity = row['Building']
        building = identities.setdefault(identity, {'Building Code':identity,'Building Description':row['Building Description'],'Site Description':'Unavailable in Building Details report'})
        site = SITE_CODES.get(building['Site Description'], 'UNASSIGNED')
        if (site, identity, row['Floor']) not in known:
            missing[(site,identity)].append(row['Floor'])
    results=[]
    for (site,identity), levels in sorted(missing.items()):
        code = 'AN' if identity=='116' else 'FMS-'+identity
        sources = [capture.FloorSource(building=code,fms_id=identity,level=level,url=BASE_URL+'ShowDrawing.aspx?'+urlencode({'sitecode':site,'bldgcode':identity,'floorcode':level})) for level in sorted(set(levels))]
        tag = 'inventory' if source_kind=='floors' else 'rooms'
        workspace = root / f'fms-20261106-{tag}-{site.lower()}-fms-{identity}'
        report = capture.capture_floors(workspace,sources,session,selection=capture.CaptureSelection(buildings={code:identity},site=site,levels=sorted(set(levels))))
        counts = dict(Counter(f.status for f in report.floors))
        results.append({'workspace':workspace.name,'building':identities[identity],'source_report':f'reports/{source_kind}-manifest.json','floors':counts})
        print('Report-only floors',site,identity,counts,flush=True)
        path = root / 'fms-20261106-supplement' / f'report-{source_kind}-capture.json'
        path.write_text(json.dumps(results,indent=2)+'\n')
    return results
