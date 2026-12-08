#!/usr/bin/env python3
"""Perth Family Finder v3.1: read-only City of Stirling diagnostics.

Drop-in replacement for discover.py. Runs under the existing GitHub Actions
workflow. Never connects to Supabase or writes to the database.
Prints bounded, sanitised diagnostics only; does not print secrets or raw HTML.
"""
from collections import Counter
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
import datetime as dt
import html
import json
import re
import sys
import time

CALENDAR = 'https://www.stirling.wa.gov.au/attractions-and-recreation/arts-and-events/events-calendar'
HOST = 'www.stirling.wa.gov.au'
PREFIX = urlparse(CALENDAR).path.rstrip('/') + '/'
MAX_DETAIL_PAGES = 8

class InspectHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.lines = []
        self.headings = []
        self.jsonld = []
        self._buf = []
        self._skip = 0
        self._heading = False
        self._ld = False
        self._ld_buf = []
    def flush(self):
        s = re.sub(r'\s+', ' ', html.unescape(' '.join(self._buf))).strip()
        if s:
            self.lines.append(s)
        self._buf = []
        return s
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'a' and a.get('href'):
            self.links.append(a['href'])
        if tag == 'script':
            self._skip += 1
            if 'ld+json' in a.get('type', '').lower():
                self._ld = True
                self._ld_buf = []
        elif tag in ('style', 'svg', 'noscript'):
            self._skip += 1
        if tag in ('h1', 'h2', 'h3'):
            self._heading = True
        if tag in ('div', 'p', 'br', 'li', 'h1', 'h2', 'h3', 'dt', 'dd', 'time', 'section', 'article'):
            self.flush()
    def handle_data(self, data):
        if self._ld:
            self._ld_buf.append(data)
        elif not self._skip:
            self._buf.append(data)
    def handle_endtag(self, tag):
        if tag in ('div', 'p', 'br', 'li', 'h1', 'h2', 'h3', 'dt', 'dd', 'time', 'section', 'article'):
            value = self.flush()
            if tag in ('h1', 'h2', 'h3') and value:
                self.headings.append(value)
                self._heading = False
        if tag == 'script':
            if self._ld:
                self.jsonld.append(''.join(self._ld_buf))
                self._ld = False
            self._skip = max(0, self._skip - 1)
        elif tag in ('style', 'svg', 'noscript'):
            self._skip = max(0, self._skip - 1)


def load(url):
    request = Request(url, headers={'User-Agent': 'Mozilla/5.0 (compatible; PerthFamilyFinderDiagnostics/3.1)', 'Accept': 'text/html,application/xhtml+xml'})
    with urlopen(request, timeout=25) as response:
        raw = response.read(3_000_001)
        if len(raw) > 3_000_000:
            raise ValueError('HTML response exceeds 3 MB diagnostic limit')
        return raw.decode('utf-8', 'replace'), response.status


def safe_text(s, maxlen=160):
    # Restrict logs to visible public page text; redact email addresses and phone numbers.
    s = re.sub(r'\s+', ' ', str(s)).strip()
    s = re.sub(r'\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b', '[email]', s)
    s = re.sub(r'(?<!\w)(?:\+61|0)[\d\s()-]{8,16}', '[phone]', s)
    return s[:maxlen]


def links_from(page):
    result = []
    for href in page.links:
        url = urljoin(CALENDAR, href).split('#')[0].split('?')[0].rstrip('/')
        p = urlparse(url)
        if p.scheme != 'https' or p.hostname != HOST:
            continue
        if p.path.startswith(PREFIX) and p.path != PREFIX.rstrip('/') and url not in result:
            result.append(url)
    return result


def sample_fields(lines):
    for field in ('Date', 'Address', 'Cost', 'Event types'):
        matches = [i for i, s in enumerate(lines) if s.casefold() == field.casefold()]
        print(f'    {field} label count: {len(matches)}')
        for i in matches[:2]:
            print('      following lines:', [safe_text(s) for s in lines[i+1:i+5]])
    candidates = [s for s in lines if re.search(r'\b(?:20\d{2}|January|February|March|April|May|June|July|August|September|October|November|December)\b', s, re.I)]
    print('    Date-looking text:', [safe_text(s) for s in candidates[:5]])


def inspect(url, detail=False):
    body, status = load(url)
    doc = InspectHTML()
    doc.feed(body)
    doc.flush()
    print(f'  HTTP {status}; HTML chars={len(body)}; links={len(doc.links)}; text segments={len(doc.lines)}; JSON-LD blocks={len(doc.jsonld)}')
    print('  Headings:', [safe_text(x) for x in doc.headings[:6]])
    if detail:
        sample_fields(doc.lines)
        print('    First visible text:', [safe_text(x) for x in doc.lines[:12]])
    return doc


def main():
    print('Perth Family Finder v3.1 | READ-ONLY DIAGNOSTIC | no Supabase writes')
    print('Timestamp (UTC):', dt.datetime.now(dt.timezone.utc).isoformat())
    print('Calendar:', CALENDAR)
    try:
        doc = inspect(CALENDAR)
    except (HTTPError, URLError, TimeoutError, ValueError) as exc:
        print(f'ERROR fetching calendar: {type(exc).__name__}: {exc}', file=sys.stderr)
        return 1
    print('  Raw link examples:', [safe_text(urljoin(CALENDAR, h), 190) for h in doc.links[:12]])
    matches = links_from(doc)
    print('  Matching detail links:', len(matches))
    for url in matches[:12]:
        print('   ', url)
    print('  Calendar date labels:')
    sample_fields(doc.lines)
    if not matches:
        print('  DIAGNOSIS: no links under the expected events-calendar path in fetched HTML.')
    for index, url in enumerate(matches[:MAX_DETAIL_PAGES], 1):
        print(f'\nDETAIL {index}/{min(len(matches),MAX_DETAIL_PAGES)}: {url}')
        try:
            inspect(url, detail=True)
        except (HTTPError, URLError, TimeoutError, ValueError) as exc:
            print(f'  ERROR detail: {type(exc).__name__}: {exc}')
        time.sleep(0.5)
    print('\nDIAGNOSTIC COMPLETE: no database changes made.')
    return 0

if __name__ == '__main__':
    sys.exit(main())
