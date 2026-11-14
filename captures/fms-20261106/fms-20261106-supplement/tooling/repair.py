import importlib
from collections import Counter
from pathlib import Path
import scraper.fms.capture as capture
capture = importlib.reload(capture)

def repair_site(session, site):
    root = Path('uploads/pipeline')
    inventory = root / ('fms-20261106-' + site.lower()) / 'inventory.json'
    report = json.loads(inventory.read_text())
    for building in report['buildings']:
        workspace = root / building['workspace']
        path = workspace / 'capture.json'
        if not path.exists():
            continue
        saved = capture.CaptureManifest.model_validate_json(path.read_bytes())
        if not saved.complete:
            saved = capture.capture_floors(workspace, [f.source for f in saved.floors], session, selection=saved.selection)
        building['floors'] = dict(Counter(f.status for f in saved.floors))
        building['status'] = 'captured' if saved.complete else 'partial'
        building['error'] = None
        print('Rechecked',site,building['code'],building['floors'],flush=True)
    temporary = inventory.with_suffix('.tmp')
    temporary.write_text(json.dumps(report,indent=2)+'\n')
    temporary.replace(inventory)
