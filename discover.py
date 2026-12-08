#!/usr/bin/env python3
"""Perth Family Finder: curated official event pages, no Google News.

Python standard library only. Event detail pages must expose machine-readable
schema.org Event JSON-LD with a startDate and location. No invented facts.
Missing/unparseable data is skipped. Permanent playgrounds require a separate
verified-attractions importer in a future iteration.
"""
import datetime as dt
import html
from html.parser import HTMLParser
import json
import os
import re
import sys
import time
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

BASE = os.getenv('SUPABASE_URL', '').rstrip('/')
KEY = os.getenv('SUPABASE_SECRET_KEY', '')
TODAY = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
MAX_DAYS = 120
SOURCES = [
    ('City of Stirling', 'https://www.stirling.wa.gov.au/attractions-and-recreation/arts-and-events/events-calendar',
     'www.stirling.wa.gov.au', '/attractions-and-recreation/arts-and-events/events-calendar/'),
    ('City of Joondalup', 'https://www.joondalup.wa.gov.au/whats-on/events-calendar',
     'www.joondalup.wa.gov.au', '/whats-on/events-calendar/'),
    ('City of Wanneroo', 'https://www.wanneroo.wa.gov.au/things-to-do/event-calendar',
     'www.wanneroo.wa.gov.au', '/'),
]
# Exclude known non-event sections and irrelevant adult-only topics.
SKIP = ('privacy', 'terms', 'contact', 'subscribe', 'news', 'policy', 'search',
        'login', 'register', 'accessibility', 'about', 'council', 'feedback')
FAMILY = ('family', 'families', 'children', 'kids', 'child', 'youth', 'teen',
          'firework', 'festival', 'market', 'food truck', 'foodtruck', 'play',
          'christmas', 'carols', 'cinema', 'movie', 'concert', 'show', 'fair',
          'outdoor', 'nature', 'craft', 'workshop', 'sport', 'community',
          'school holiday', 'all ages', 'exhibition', 'music')
EXCLUDE = ('adults only', '18+', 'seniors only', 'aged 0-2', 'babies only',
           'toddler only', 'business networking', 'governance workshop')


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.scripts = []
        self._script = False
        self._chunks = []
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'a' and attrs.get('href'):
            self.links.append(attrs['href'])
        if tag == 'script' and 'ld+json' in attrs.get('type', '').lower():
            self._script = True
            self._chunks = []
    def handle_data(self, data):
        if self._script:
            self._chunks.append(data)
    def handle_endtag(self, tag):
        if tag == 'script' and self._script:
            self.scripts.append(''.join(self._chunks))
            self._script = False


def fetch(url, headers=None, method='GET', payload=None):
    req = Request(url, data=payload, method=method, headers=headers or {
        'User-Agent': 'PerthFamilyFinder/2.0 (personal family event discovery)',
        'Accept': 'text/html,application/xhtml+xml'})
    with urlopen(req, timeout=25) as r:
        return r.read().decode('utf-8', 'replace')


def schema_events(page):
    def walk(node):
        if isinstance(node, list):
            for item in node:
                yield from walk(item)
        elif isinstance(node, dict):
            types = node.get('@type', [])
            if isinstance(types, str):
                types = [types]
            if any(str(t).split('/')[-1].lower() == 'event' for t in types):
                yield node
            for key in ('@graph', 'mainEntity', 'itemListElement'):
                if key in node:
                    yield from walk(node[key])
    for raw in page.scripts:
        try:
            yield from walk(json.loads(raw))
        except (ValueError, TypeError):
            continue


def date_from(value):
    if not value:
        return None
    if isinstance(value, list):
        value = next((v for v in value if isinstance(v, str)), '')
    if not isinstance(value, str):
        return None
    m = re.search(r'\b(20\d{2}-\d{2}-\d{2})\b', value)
    if not m:
        return None
    try:
        return dt.date.fromisoformat(m.group(1))
    except ValueError:
        return None


def plain(value):
    return re.sub(r'\s+', ' ', re.sub('<[^>]+>', ' ', html.unescape(str(value or '')))).strip()


def location_text(loc):
    if isinstance(loc, list):
        loc = next((x for x in loc if x), None)
    if isinstance(loc, str):
        return plain(loc)
    if not isinstance(loc, dict):
        return ''
    address = loc.get('address') or {}
    if isinstance(address, str):
        address = {'streetAddress': address}
    bits = [loc.get('name', '')]
    if isinstance(address, dict):
        bits.extend(address.get(k, '') for k in ('streetAddress', 'addressLocality', 'addressRegion'))
    return ', '.join(plain(x) for x in bits if x)


def category_for(text):
    t = text.lower()
    if 'firework' in t:
        return 'Fireworks'
    if any(x in t for x in ('food truck', 'foodtruck', 'market', 'street food')):
        return 'Food & markets'
    if any(x in t for x in ('playground', 'nature play', 'play space')):
        return 'Playgrounds'
    if any(x in t for x in ('hike', 'trail', 'nature walk', 'outdoor adventure')):
        return 'Outdoor adventures'
    return 'Family events'


def convert(event, detail_url, source):
    title = plain(event.get('name'))
    description = plain(event.get('description'))
    when = date_from(event.get('startDate'))
    place = location_text(event.get('location'))
    content = (title + ' ' + description).lower()
    if not title or not when or not place:
        return None
    if not (TODAY <= when <= TODAY + dt.timedelta(days=MAX_DAYS)):
        return None
    if not any(word in content for word in FAMILY) or any(word in content for word in EXCLUDE):
        return None
    # Reject online-only events; avoid mistaking national/overseas events for Perth.
    if 'virtual' in str(event.get('eventAttendanceMode', '')).lower() or 'online only' in place.lower():
        return None
    # Source is a Perth council calendar; retain organiser-supplied venue, don't guess suburb.
    offers = event.get('offers')
    if isinstance(offers, list):
        offers = offers[0] if offers else None
    cost = None
    if isinstance(offers, dict):
        price = offers.get('price')
        if price is not None:
            cost = 'Free' if str(price) in ('0', '0.00') else str(price) + (' ' + str(offers.get('priceCurrency', 'AUD')))
    start = event.get('startDate')
    if not isinstance(start, str):
        start = when.isoformat()
    return {
        'title': title[:250],
        'description': (description or 'See organiser listing for event details.')[:1200],
        'category': category_for(content),
        'location': place[:500],
        'event_date': start,
        'cost': cost,
        'source_url': detail_url,
    }


def candidate_links(page, base, host, prefix):
    found = []
    for href in page.links:
        url = urljoin(base, href).split('#')[0].split('?')[0].rstrip('/')
        parsed = urlparse(url)
        if parsed.scheme != 'https' or parsed.hostname != host:
            continue
        path = parsed.path.lower()
        if not path.startswith(prefix.lower()) or path.rstrip('/') == urlparse(base).path.rstrip('/').lower():
            continue
        if any('/' + word + '/' in path for word in SKIP):
            continue
        if url not in found:
            found.append(url)
    return found[:50]


def save(row):
    payload = json.dumps([row]).encode()
    headers = {'apikey': KEY, 'Content-Type': 'application/json',
               'Prefer': 'resolution=ignore-duplicates,return=minimal'}
    fetch(BASE + '/rest/v1/activities?on_conflict=source_url', headers, 'POST', payload)


def main():
    if not BASE.startswith('https://') or not KEY:
        print('Missing SUPABASE_URL or SUPABASE_SECRET_KEY.', file=sys.stderr)
        return 1
    inspected = accepted = failures = 0
    for name, listing, host, prefix in SOURCES:
        print(f'Checking {name}: {listing}', flush=True)
        try:
            page = Page(); page.feed(fetch(listing))
            links = candidate_links(page, listing, host, prefix)
            print(f'  {len(links)} candidate detail links', flush=True)
        except Exception as exc:
            print(f'  Source unavailable: {exc}', flush=True)
            failures += 1
            continue
        for link in links:
            try:
                p = Page(); p.feed(fetch(link))
                inspected += 1
                rows = [row for ev in schema_events(p) if (row := convert(ev, link, name))]
                for row in rows:
                    save(row)
                    accepted += 1
            except HTTPError as exc:
                if exc.code in (401, 403) and 'supabase.co' in str(exc.url):
                    print(f'Supabase rejected writes (HTTP {exc.code}).', file=sys.stderr)
                    return 1
                print(f'  Skipping inaccessible detail: HTTP {exc.code} {link}', flush=True)
            except (URLError, TimeoutError, ValueError) as exc:
                print(f'  Skipping detail: {type(exc).__name__}: {exc}', flush=True)
            time.sleep(0.35)
        time.sleep(2)
    print(f'Summary: {inspected} detail pages checked, {accepted} valid event writes '
          f'(including duplicates ignored), {failures} unavailable sources.', flush=True)
    if failures == len(SOURCES):
        print('All official sources unavailable; failing workflow.', file=sys.stderr)
        return 1
    if not accepted:
        print('No eligible structured upcoming events found. No generic headlines inserted.', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
