#!/usr/bin/env python3
"""Collect unverified Perth family discovery leads into Supabase.

Requires GitHub Actions secrets SUPABASE_URL and SUPABASE_SECRET_KEY.
Only source headlines are collected; dates, venues and prices are NOT verified.
"""
import json
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

BASE = os.environ.get('SUPABASE_URL', '').rstrip('/')
KEY = os.environ.get('SUPABASE_SECRET_KEY', '')
QUERIES = {
    'Fireworks': 'Perth WA fireworks festival',
    'Food & markets': 'Perth WA food truck markets',
    'Playgrounds': 'Perth WA playground opening',
    'Family events': 'Perth WA family festival',
    'Outdoor adventures': 'Perth WA new park attraction',
}


def request(url, headers=None, data=None, method=None, attempts=3):
    """Retry transient errors, honouring Retry-After when possible."""
    for attempt in range(attempts):
        req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            body = exc.read().decode('utf-8', 'replace')[:350]
            if exc.code in (429, 500, 502, 503, 504) and attempt < attempts - 1:
                retry_after = exc.headers.get('Retry-After', '')
                try:
                    delay = min(90, max(1, int(retry_after)))
                except ValueError:
                    delay = 8 * (2 ** attempt) + random.uniform(0, 3)
                print(f'HTTP {exc.code}; retrying in {delay:.0f}s', flush=True)
                time.sleep(delay)
                continue
            raise RuntimeError(f'HTTP {exc.code}: {body}') from None
        except urllib.error.URLError as exc:
            if attempt == attempts - 1:
                raise RuntimeError(f'Network error: {exc.reason}') from None
            time.sleep(4 * (attempt + 1))


def news_items(query):
    url = ('https://news.google.com/rss/search?q='
           + urllib.parse.quote(query + ' when:14d')
           + '&hl=en-AU&gl=AU&ceid=AU:en')
    xml = request(url, headers={'User-Agent': 'Mozilla/5.0 (compatible; PerthFamilyFinder/1.0)'}, attempts=2)
    root = ET.fromstring(xml)
    for item in root.findall('./channel/item')[:12]:
        title = (item.findtext('title') or '').strip()
        link = (item.findtext('link') or '').strip()
        if title and link.startswith('https://'):
            yield title, link


def insert_lead(title, link, category):
    # A secret key is sent as an apikey, NOT as a bearer JWT.
    # PostgREST accepts the new sb_secret_* key through the apikey header.
    row = {
        'title': title[:250],
        'description': ('Unverified discovery lead from recent news. '
                        'Check the linked source for date, location, suitability and cost.'),
        'category': category,
        'source_url': link,
        'event_date': None,
    }
    headers = {
        'apikey': KEY,
        'Content-Type': 'application/json',
        'Prefer': 'resolution=ignore-duplicates,return=minimal',
    }
    url = BASE + '/rest/v1/activities?on_conflict=source_url'
    request(url, headers=headers, data=json.dumps([row]).encode('utf-8'), method='POST')


def main():
    if not BASE.startswith('https://') or not KEY:
        print('Missing/invalid SUPABASE_URL or SUPABASE_SECRET_KEY GitHub Actions secret.', file=sys.stderr)
        return 1
    inserted = 0
    failed_inserts = 0
    feed_failures = 0
    leads_found = 0
    seen = set()
    for category, query in QUERIES.items():
        try:
            leads = list(news_items(query))
            print(f'{category}: retrieved {len(leads)} candidate headlines', flush=True)
        except Exception as exc:
            feed_failures += 1
            print(f'Feed issue [{category}]: {exc}', flush=True)
            time.sleep(6)
            continue
        for title, link in leads:
            if link in seen:
                continue
            seen.add(link)
            leads_found += 1
            try:
                insert_lead(title, link, category)
                inserted += 1  # Includes duplicates ignored by Supabase; not necessarily new rows.
            except Exception as exc:
                failed_inserts += 1
                print(f'Insert issue [{category}]: {exc}', flush=True)
                # An auth/configuration problem should fail fast, not spam every lead.
                if 'HTTP 401:' in str(exc) or 'HTTP 403:' in str(exc):
                    print('Authentication/authorization rejected by Supabase. Check the secret key type and project URL.', file=sys.stderr)
                    return 1
        time.sleep(10 + random.uniform(0, 3))
    print(f'Summary: {leads_found} unique leads, {inserted} accepted requests (duplicates possible), '
          f'{failed_inserts} failed inserts, {feed_failures} failed feeds.', flush=True)
    if failed_inserts or (leads_found == 0 and feed_failures):
        return 1
    if leads_found == 0:
        print('No candidate leads found; no database changes made.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
