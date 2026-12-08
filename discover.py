#!/usr/bin/env python3
"""Perth Family Finder v3: City of Stirling event-detail importer.

Uses the council's visible Date / Address / Cost fields, not Google News or
JSON-LD alone. Conservative: skips uncertain dates and venues. No extra pip deps.
Existing GitHub Actions secrets: SUPABASE_URL, SUPABASE_SECRET_KEY.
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

CALENDAR = 'https://www.stirling.wa.gov.au/attractions-and-recreation/arts-and-events/events-calendar'
BASE = os.getenv('SUPABASE_URL', '').rstrip('/')
KEY = os.getenv('SUPABASE_SECRET_KEY', '')
TODAY = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
MONTHS = {m.lower(): i for i, m in enumerate(('January','February','March','April','May','June','July','August','September','October','November','December'), 1)}
FAMILY_TERMS = ('families', 'family', 'children', 'kids', 'child', 'youth', 'teen', 'firework', 'market', 'festival', 'carols', 'christmas', 'movie', 'cinema', 'fair', 'playground', 'school holiday', 'all ages', 'food truck', 'outdoor', 'concert', 'craft', 'workshop', 'community', 'music', 'nature')
EXCLUDE = ('seniors club', 'retired blokes', 'adults only', '18+', 'mahjong', 'justice of the peace', 'tai chi', 'business networking')

class Document(HTMLParser):
    def __init__(self):
        super().__init__(); self.links=[]; self.lines=[]; self._buf=[]; self._skip=0; self._heading=False; self.headings=[]
    def handle_starttag(self, tag, attrs):
        a=dict(attrs)
        if tag=='a' and a.get('href'): self.links.append(a['href'])
        if tag in ('script','style','svg','noscript'): self._skip+=1
        if tag in ('h1','h2'): self._heading=True
        if tag in ('div','p','br','li','h1','h2','h3','dt','dd','time','section','article'): self.flush()
    def handle_data(self, data):
        if not self._skip: self._buf.append(data)
    def handle_endtag(self, tag):
        if tag in ('div','p','br','li','h1','h2','h3','dt','dd','time','section','article'):
            s=self.flush()
            if tag in ('h1','h2'):
                if s: self.headings.append(s)
                self._heading=False
        if tag in ('script','style','svg','noscript'): self._skip=max(0,self._skip-1)
    def flush(self):
        s=re.sub(r'\s+',' ',html.unescape(' '.join(self._buf))).strip()
        if s: self.lines.append(s)
        self._buf=[]
        return s


def get(url, headers=None, data=None, method='GET'):
    req=Request(url,data=data,method=method,headers=headers or {'User-Agent':'Mozilla/5.0 (compatible; PerthFamilyFinder/3.0)','Accept':'text/html'})
    with urlopen(req,timeout=30) as r: return r.read().decode('utf-8','replace')


def detail_links(doc):
    prefix=urlparse(CALENDAR).path.rstrip('/')+'/'
    out=[]
    for href in doc.links:
        u=urljoin(CALENDAR,href).split('#')[0].split('?')[0]
        p=urlparse(u)
        if p.scheme!='https' or p.hostname!='www.stirling.wa.gov.au': continue
        if not p.path.startswith(prefix): continue
        if p.path.rstrip('/')==urlparse(CALENDAR).path.rstrip('/'): continue
        if any(x in p.path for x in ('promote-your-event','/search','/filter')): continue
        if u not in out: out.append(u)
    return out[:80]


def field(lines,label):
    # Council event pages have separate Date / Address / Cost labels.
    for i,s in enumerate(lines):
        if s.lower()==label.lower():
            return ' '.join(lines[i+1:i+4])[:350]
        if s.lower().startswith(label.lower()+':'):
            return s[len(label)+1:].strip()
    return ''


def parse_dates(s):
    # E.g. "4.30pm - 9.00pm, 20 December 2026" or "Friday 27 November – Sunday 27 December 2026"
    pattern=r'\b(\d{1,2})\s+('+'|'.join(MONTHS)+r')\s+(20\d{2})\b'
    found=[]
    for day,month,year in re.findall(pattern,s,re.I):
        try: found.append(dt.date(int(year),MONTHS[month.lower()],int(day)))
        except ValueError: pass
    return found


def category(s):
    t=s.lower()
    if 'firework' in t: return 'Fireworks'
    if any(w in t for w in ('food truck','foodtruck','market','street food')): return 'Food & markets'
    if any(w in t for w in ('playground','nature play','play space')): return 'Playgrounds'
    if any(w in t for w in ('hiking','trail','nature walk')): return 'Outdoor adventures'
    return 'Family events'


def parse_event(doc,url):
    lines=doc.lines
    title=next((x for x in doc.headings if x.lower() not in ('events calendar','city of stirling - events calendar') and len(x)>4), '')
    # Some templates put site name in H1; use URL slug only as a fallback for title.
    if not title or 'city of stirling' in title.lower():
        title=urlparse(url).path.rstrip('/').split('/')[-1].replace('-',' ').title()
    date_block=field(lines,'Date')
    address_block=field(lines,'Address')
    cost_block=field(lines,'Cost')
    dates=parse_dates(date_block)
    if not dates:
        # Event may have Date and value merged or a range with year only on the end.
        dates=parse_dates(' '.join(lines[max(0,next((i for i,s in enumerate(lines) if s.lower()=='date'),0)):][:8]))
    if not dates: return None,'no explicit date'
    # For a range, retain an ongoing event until its final listed date.
    start,end=dates[0],dates[-1]
    if end<TODAY or start>TODAY+dt.timedelta(days=120): return None,'outside next 120 days'
    if not address_block or address_block.lower().startswith(('cost','event types','get directions','date')):
        return None,'missing venue'
    text=' '.join(lines)
    relevance=(title+' '+text[:1800]).lower()
    if not any(x in relevance for x in FAMILY_TERMS): return None,'not family oriented'
    if any(x in title.lower() for x in EXCLUDE): return None,'adult-only / low relevance'
    # Strip adjacent field labels from the extracted address.
    address=re.split(r'\b(Get directions|Cost|Event types|Book now)\b',address_block,flags=re.I)[0].strip()
    if len(address)<5: return None,'invalid venue'
    # Prefer actual event description after contact fields; don't manufacture details.
    desc=''
    for marker in ('Contact details','Book now','Event types'):
        if marker in lines:
            idx=lines.index(marker)
            candidates=[x for x in lines[idx+1:idx+18] if len(x)>65 and x not in (title,address)]
            if candidates: desc=candidates[0];break
    if not desc:
        desc=next((x for x in lines if len(x)>75 and title.lower() not in x.lower() and 'community events calendar' not in x.lower()),'See the City of Stirling event page for full details.')
    cost='Free' if re.search(r'\bfree\b',cost_block,re.I) else (cost_block[:100] if cost_block and not cost_block.lower().startswith('event types') else None)
    return {'title':title[:250],'description':desc[:1000],'category':category(title+' '+desc),
            'location':address[:400],'event_date':max(start,TODAY).isoformat(),
            'cost':cost,'source_url':url},'accepted'


def save(row):
    headers={'apikey':KEY,'Content-Type':'application/json','Prefer':'resolution=ignore-duplicates,return=minimal'}
    get(BASE+'/rest/v1/activities?on_conflict=source_url',headers,json.dumps([row]).encode(),'POST')


def main():
    if not BASE.startswith('https://') or not KEY:
        print('Missing Supabase secrets',file=sys.stderr);return 1
    try:
        doc=Document();doc.feed(get(CALENDAR));doc.flush()
        links=detail_links(doc)
    except Exception as exc:
        print(f'Cannot load Stirling calendar: {exc}',file=sys.stderr);return 1
    print(f'Stirling: {len(links)} candidate detail links',flush=True)
    counts={};writes=0;errors=0
    for url in links:
        try:
            p=Document();p.feed(get(url));p.flush()
            row,reason=parse_event(p,url)
            counts[reason]=counts.get(reason,0)+1
            if row:
                save(row);writes+=1
                print(f'ACCEPT: {row["title"]} | {row["event_date"]} | {row["location"]}',flush=True)
            else:
                print(f'SKIP ({reason}): {url.rsplit("/",1)[-1]}',flush=True)
        except HTTPError as exc:
            print(f'ERROR HTTP {exc.code}: {url}',flush=True);errors+=1
            if 'supabase.co' in exc.url and exc.code in (401,403):return 1
        except (URLError,TimeoutError,ValueError) as exc:
            print(f'ERROR {type(exc).__name__}: {url}: {exc}',flush=True);errors+=1
        time.sleep(0.4)
    print(f'SUMMARY: {len(links)} links, {writes} accepted writes (duplicates may be ignored), {errors} errors; rejection reasons: {counts}',flush=True)
    if not links or errors>=len(links):return 1
    return 0

if __name__=='__main__':sys.exit(main())
