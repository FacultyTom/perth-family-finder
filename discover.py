#!/usr/bin/env python3
"""Perth Family Finder v3.2: targeted City of Stirling event importer.

Discover URLs from the official calendar's 'Next event' links, plus XML sitemaps
when available. Parse visible event fields. No Google News or invented details.
Requires existing SUPABASE_URL and SUPABASE_SECRET_KEY Actions secrets.
"""
import datetime as dt
import html
from html.parser import HTMLParser
import json
import os
import re
import sys
import time
from collections import Counter, deque
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
import xml.etree.ElementTree as ET

HOST = 'www.stirling.wa.gov.au'
CALENDAR = 'https://' + HOST + '/attractions-and-recreation/arts-and-events/events-calendar'
PREFIX = urlparse(CALENDAR).path + '/'
SEED = CALENDAR + '/city-of-stirling-christmas-lights-2026'
BASE = os.environ.get('SUPABASE_URL', '').rstrip('/')
KEY = os.environ.get('SUPABASE_SECRET_KEY', '')
TODAY = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
MAX_PAGES = 110
FAMILY = ('family', 'families', 'children', 'kids', 'child', 'teen', 'youth',
          'firework', 'market', 'festival', 'carols', 'christmas', 'movie',
          'cinema', 'fair', 'playground', 'school holiday', 'all ages',
          'food truck', 'outdoor', 'concert', 'craft', 'workshop', 'community',
          'music', 'nature', 'exhibition', 'free')
EXCLUDE = ('adults only', '18+ only', 'seniors only', 'retired blokes',
           'business networking', 'justice of the peace')
MONTHS = {name.lower(): i for i, name in enumerate(
    'January February March April May June July August September October November December'.split(), 1)}
DATE_RE = re.compile(r'\b(\d{1,2})\s+(' + '|'.join(MONTHS) + r')(?:\s+(20\d{2}))?\b', re.I)


def request(url, *, data=None, headers=None, method='GET'):
    h = headers or {'User-Agent': 'Mozilla/5.0 (compatible; PerthFamilyFinder/3.2)',
                    'Accept': 'text/html,application/xml,text/xml'}
    req = Request(url, data=data, headers=h, method=method)
    with urlopen(req, timeout=30) as response:
        raw = response.read(3_000_001)
        if len(raw) > 3_000_000:
            raise ValueError('Response exceeds 3 MB')
        return raw.decode('utf-8', 'replace')


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.lines = []
        self.headings = []
        self.links = []
        self._buf = []
        self._skip = 0
        self._heading = False
        self._link = None
    def flush(self):
        value = re.sub(r'\s+', ' ', html.unescape(' '.join(self._buf))).strip()
        if value:
            self.lines.append(value)
        self._buf = []
        return value
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'a' and a.get('href'):
            self._link = {'href': a['href'], 'text': []}
        if tag in ('script', 'style', 'noscript', 'svg'):
            self._skip += 1
        if tag in ('h1', 'h2', 'h3'):
            self._heading = True
        if tag in ('div', 'p', 'br', 'li', 'h1', 'h2', 'h3', 'dt', 'dd', 'time', 'section', 'article'):
            self.flush()
    def handle_data(self, data):
        if not self._skip:
            self._buf.append(data)
            if self._link is not None:
                self._link['text'].append(data)
    def handle_endtag(self, tag):
        if tag in ('div', 'p', 'br', 'li', 'h1', 'h2', 'h3', 'dt', 'dd', 'time', 'section', 'article'):
            value = self.flush()
            if tag in ('h1', 'h2', 'h3') and value:
                self.headings.append(value)
                self._heading = False
        if tag == 'a' and self._link is not None:
            self._link['text'] = re.sub(r'\s+', ' ', ' '.join(self._link['text'])).strip()
            self.links.append(self._link)
            self._link = None
        if tag in ('script', 'style', 'noscript', 'svg'):
            self._skip = max(0, self._skip - 1)


def parse_page(url):
    p = Page()
    p.feed(request(url))
    p.flush()
    return p


def valid_detail(url):
    p = urlparse(url)
    slug = p.path[len(PREFIX):].strip('/') if p.path.startswith(PREFIX) else ''
    return (p.scheme == 'https' and p.hostname == HOST and bool(slug)
            and '/' not in slug and slug not in ('promote-your-event',))


def discover_sitemaps():
    urls = set()
    try:
        robots = request('https://' + HOST + '/robots.txt')
        maps = re.findall(r'^Sitemap:\s*(\S+)', robots, re.I | re.M)
    except Exception as exc:
        print('Sitemap discovery: robots unavailable:', type(exc).__name__)
        maps = []
    maps += ['https://' + HOST + '/sitemap.xml']
    queue = deque(dict.fromkeys(maps))
    checked = set()
    while queue and len(checked) < 20 and len(urls) < 300:
        url = queue.popleft()
        if url in checked or urlparse(url).hostname != HOST:
            continue
        checked.add(url)
        try:
            root = ET.fromstring(request(url))
        except Exception as exc:
            print('Sitemap unavailable:', urlparse(url).path, type(exc).__name__)
            continue
        for el in root.iter():
            if el.tag.split('}')[-1] != 'loc' or not el.text:
                continue
            loc = el.text.strip().split('?')[0].rstrip('/')
            if loc.endswith('.xml') and urlparse(loc).hostname == HOST:
                queue.append(loc)
            elif valid_detail(loc):
                urls.add(loc)
    print('Sitemap event URLs:', len(urls), 'sitemaps inspected:', len(checked))
    return sorted(urls)


def field(lines, label):
    for i, s in enumerate(lines):
        if s.casefold() == label.casefold():
            return lines[i + 1] if i + 1 < len(lines) else ''
    return ''


def date_range(text):
    found = list(DATE_RE.finditer(text))
    if not found:
        return None
    explicit = [int(m.group(3)) for m in found if m.group(3)]
    if not explicit:
        return None  # Never guess a year.
    dates = []
    for m in found:
        year = int(m.group(3)) if m.group(3) else explicit[-1]
        try:
            dates.append(dt.date(year, MONTHS[m.group(2).lower()], int(m.group(1))))
        except ValueError:
            return None
    return dates[0], dates[-1]


def category(text):
    text = text.lower()
    if 'firework' in text:
        return 'Fireworks'
    if any(x in text for x in ('food truck', 'foodtruck', 'market')):
        return 'Food & markets'
    if any(x in text for x in ('playground', 'nature play')):
        return 'Playgrounds'
    if any(x in text for x in ('trail', 'hiking', 'nature walk')):
        return 'Outdoor adventures'
    return 'Family events'


def extract(page, url):
    title = next((x for x in page.headings if x.lower() not in ('events calendar', 'discover more in stirling')), '')
    if not title:
        return None, 'no title'
    date_text = field(page.lines, 'Date')
    dates = date_range(date_text)
    if not dates:
        # Only use a fully written date elsewhere on the same official event page.
        # For example, Stirling Christmas Lights gives the year in its description.
        nearby = ' '.join(page.lines)
        matches = re.findall(r'\b(?:\d{1,2}\s+(?:' + '|'.join(MONTHS) + r')\s+20\d{2})\b', nearby, re.I)
        for candidate in matches:
            parsed = date_range(candidate)
            if parsed and candidate.split()[1].lower() in date_text.lower():
                dates = parsed
                break
    if not dates:
        # Event pages may omit the year in the Date field but include it in
        # the description. Do not infer it: log and skip for review.
        return None, 'no explicit full date'
    start, end = dates
    if end < TODAY or start > TODAY + dt.timedelta(days=120):
        return None, 'expired or beyond 120 days'
    location = field(page.lines, 'Address')
    if not location or location.lower() in ('cost', 'get directions', 'event types'):
        return None, 'missing location'
    text = ' '.join(page.lines)
    if not any(x in text.lower() for x in FAMILY) or any(x in title.lower() for x in EXCLUDE):
        return None, 'not family relevant'
    # Extract a descriptive paragraph, excluding global navigation and alerts.
    start_idx = next((i for i, x in enumerate(page.lines) if x == 'Contact details'), 0)
    description = next((x for x in page.lines[start_idx+1:] if len(x) >= 85 and
                        'community events calendar showcases' not in x.lower() and
                        'copyright' not in x.lower() and
                        'emergency animal disease' not in x.lower()), '')
    if not description:
        return None, 'missing description'
    cost = field(page.lines, 'Cost')
    row = {'title': title[:250], 'description': description[:1200],
           'category': category(title + ' ' + description),
           'location': location[:400], 'event_date': max(TODAY, start).isoformat(),
           'cost': cost[:100] if cost else None, 'source_url': url}
    return row, 'accepted'


def next_links(page, current):
    out = []
    for link in page.links:
        text = link['text'].lower()
        if 'next event' in text or 'previous event' in text:
            url = urljoin(current, link['href']).split('?')[0].split('#')[0].rstrip('/')
            if valid_detail(url):
                out.append(url)
    return out


def save(row):
    headers = {'apikey': KEY, 'Content-Type': 'application/json',
               'Prefer': 'resolution=ignore-duplicates,return=minimal'}
    request(BASE + '/rest/v1/activities?on_conflict=source_url', data=json.dumps([row]).encode(),
            method='POST', headers=headers)


def main():
    if not BASE.startswith('https://') or not KEY:
        print('Missing SUPABASE_URL or SUPABASE_SECRET_KEY', file=sys.stderr)
        return 1
    sitemap_urls = discover_sitemaps()
    # Next/previous links are a fallback for calendars populated dynamically.
    queue = deque([SEED] + sitemap_urls)
    seen = set()
    reasons = Counter()
    accepted = 0
    errors = 0
    while queue and len(seen) < MAX_PAGES:
        url = queue.popleft()
        if url in seen or not valid_detail(url):
            continue
        seen.add(url)
        try:
            page = parse_page(url)
            for next_url in next_links(page, url):
                if next_url not in seen and next_url not in queue:
                    queue.append(next_url)
            row, reason = extract(page, url)
            reasons[reason] += 1
            if row:
                save(row)
                accepted += 1
                print('ACCEPT:', row['title'], '|', row['event_date'], '|', row['location'], flush=True)
            else:
                print('SKIP:', reason, '|', url.rsplit('/', 1)[-1], flush=True)
        except HTTPError as exc:
            errors += 1
            print('HTTP ERROR:', exc.code, urlparse(url).path, flush=True)
            if 'supabase.co' in str(exc.url) and exc.code in (401, 403):
                return 1
        except (URLError, TimeoutError, ValueError) as exc:
            errors += 1
            print('PAGE ERROR:', type(exc).__name__, urlparse(url).path, flush=True)
        time.sleep(0.35)
    print('SUMMARY:', len(seen), 'pages checked;', accepted,
          'accepted write requests (duplicates may be ignored);', errors,
          'errors; rejection reasons:', dict(reasons), flush=True)
    if not seen or errors == len(seen):
        return 1
    if not accepted:
        print('No validated events inserted. Check rejection reasons and source pages.', flush=True)
    return 0

if __name__ == '__main__':
    sys.exit(main())
