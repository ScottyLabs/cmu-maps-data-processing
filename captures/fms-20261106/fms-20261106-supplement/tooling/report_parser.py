import re
from html.parser import HTMLParser

class ReportParser(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.fields = {}
        self.headers = []
        self.rows = []
        self.links = []
        self.cell = None
        self.row = None
        self.header = False
        self.feed(text)
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'input' and a.get('name') and a.get('type') in {'hidden','text'}:
            self.fields[a['name']] = a.get('value','')
        if tag == 'tr':
            self.row = [] if a.get('class') in {'rgRow', 'rgAltRow'} else None
        if tag in {'td','th'}:
            self.header = tag=='th' and a.get('class')=='rgHeader'
            self.cell = []
        if tag in {'a','input'}:
            self.links.append({k: a[k] for k in ('id','name','type','title','href','onclick') if k in a})
    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)
    def handle_endtag(self, tag):
        if tag in {'td','th'} and self.cell is not None:
            value = ' '.join(''.join(self.cell).split())
            if self.header:
                self.headers.append(value)
            if self.row is not None:
                self.row.append(value)
            self.cell = None
            self.header = False
        if tag == 'tr' and self.row is not None:
            self.rows.append(self.row)
            self.row = None
