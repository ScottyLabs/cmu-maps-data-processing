"""Capture paged, allowlisted space reports, never form state or user records."""
import json
import html
import re
import time
from pathlib import Path
exec(Path('uploads/fms-tools/report_parser.py').read_text())
REPORT_ROOT = Path('uploads/pipeline/fms-20261106-supplement/reports')
REPORT_ROOT.mkdir(parents=True, exist_ok=True)

def metadata(text, key):
    match = re.search(re.escape(key) + r'\\*":(\d+)', text)
    if not match:
        raise ValueError('Missing paging metadata: ' + key)
    return int(match[1])

def capture_report(session, name, key, allowed):
    url = 'https://fmsystems.cmu.edu/FMInteract/NewFormView.aspx?dv_key=' + key + '&act_code=Q'
    response = session.get(url, timeout=90)
    response.raise_for_status()
    page = ReportParser(response.text)
    grid = 'ctl00$contentPlaceHolderMain$detailView$gridView$radListItems'
    table = grid + '$ctl00'
    data = page.fields.copy()
    data.update({'__EVENTTARGET': grid, '__EVENTARGUMENT': f'FireCommand:{table};PageSize;500'})
    response = session.post(url, data=data, timeout=90)
    response.raise_for_status()
    total = metadata(response.text, 'VirtualItemCount')
    count = metadata(response.text, 'PageCount')
    rows = []
    pages = []
    headers = None
    for index in range(count):
        page = ReportParser(response.text)
        actual_index = metadata(response.text, 'CurrentPageIndex')
        if actual_index != index or metadata(response.text, 'VirtualItemCount') != total:
            raise ValueError(f'Report paging changed: index={actual_index} wanted={index} total={metadata(response.text, chr(86)+"irtualItemCount")} wanted_total={total}')
        if headers is None:
            headers = page.headers
        if headers != page.headers or any(len(row) != len(headers) for row in page.rows):
            raise ValueError('Unexpected report columns')
        selected = [{column: value for column, value in zip(headers,row) if column in allowed} for row in page.rows]
        key_match = re.search(r'"_clientKeyValues":', response.text)
        if not key_match:
            raise ValueError('Missing stable report keys')
        key_values, _ = json.JSONDecoder().raw_decode(response.text[key_match.end():])
        if set(key_values) != {str(i) for i in range(len(selected))}:
            raise ValueError('Report key/row count mismatch')
        for row_index, row in enumerate(selected):
            keys = key_values[str(row_index)]
            row['source_auto_key'] = keys['auto_key']
            row['source_primary_key'] = keys['PRIMARY_KEY']
        if len(page.rows) != min(500, total-index*500):
            raise ValueError('Incomplete report page')
        rows.extend(selected)
        record = {'index': index, 'rows': len(selected)}
        pages.append(record)
        (REPORT_ROOT / f'{name}-page-{index:04d}.json').write_text(json.dumps({'source': url,'page':index,'records':selected}, indent=2)+'\n')
        (REPORT_ROOT / f'{name}-manifest.json').write_text(json.dumps({'source':url,'expected_records':total,'expected_pages':count,'captured_records':len(rows),'pages':pages,'complete':len(rows)==total,'columns':list(allowed)}, indent=2)+'\n')
        print(f'{name}: page {index+1}/{count}, {len(rows)}/{total} records',flush=True)
        if index+1<count:
            data = page.fields.copy()
            links = [(html.unescape(attrs), re.sub('<[^>]+>', '', text).strip()) for attrs, text in re.findall(r'<a\b([^>]*)>(.*?)</a>', response.text, re.S)]
            desired = [attrs for attrs,text in links if text == str(index+2) and '__doPostBack' in attrs]
            if not desired:
                desired = [attrs for attrs,text in links if 'Next Pages' in attrs]
            if len(desired) != 1:
                raise ValueError('Cannot identify next report page')
            match = re.search(r"__doPostBack\('([^']+)','([^']*)'\)", desired[0])
            if not match:
                raise ValueError('Invalid paging link')
            data.update({'__EVENTTARGET':match[1],'__EVENTARGUMENT':match[2]})
            time.sleep(0.15)
            response = session.post(url,data=data,timeout=90)
            response.raise_for_status()
    return rows

ROOM_FIELDS = {'Building Code','Building Description','Address','Floor','Room #','Room Name','Area','C-Level Org','E-Level Org','Dept/Org','Department','Space Class Description','Space Use (FICM)','Description','Philanthropic Name'}
