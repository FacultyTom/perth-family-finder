#!/usr/bin/env python3
"""Perth Family Finder v3.3: City of Stirling importer with strict family relevance.
Standard library only. Replaces discover.py; existing GitHub Actions secrets work.
Only clearly family-oriented events are imported. Existing rows are NOT removed.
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
CALENDAR = f'https://{HOST}/attractions-and-recreation/arts-and-events/events-calendar'
PREFIX = urlparse(CALENDAR).path + '/'
SEED = CALENDAR + '/city-of-stirling-christmas-lights-2026'
BASE = os.getenv('SUPABASE_URL', '').rstrip('/')
KEY = os.getenv('SUPABASE_SECRET_KEY', '')
TODAY = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
MAX_PAGES = 110
MONTHS = {x.lower(): i for i, x in enumerate('January February March April May June July August September October November December'.split(), 1)}
DATE_RE = re.compile(r'\b(\d{1,2})\s+(' + '|'.join(MONTHS) + r')(?:\s+(20\d{2}))?\b', re.I)

# Explicit exclusion wins even when an unrelated word such as 'community' occurs.
BLOCK = (
    r'\bwills?\b.{0,30}\bestate\b', r'\bestate planning\b',
    r'\bretired blokes?\b', r'\bseniors? (?:club|only|program|group)\b',
    r'\baged care\b', r'\bpower of attorney\b', r'\bprobate\b',
    r'\btransforming your verge\b', r'\bwaterwise gardening\b',
    r'\bverge (?:garden|planting|workshop)\b', r'\bjustice of the peace\b',
    r'\b(adults? only|18\+|over 18s|business networking)\b',
    r'\bfinancial (?:planning|literacy) seminar\b',
    r'\btech help for seniors\b',
)
STRONG = (
    r'\bfamil(?:y|ies)[ -]friendly\b', r'\bfamilies and children\b',
    r'\bfor (?:kids|children|families|teens)\b', r'\bkids? (?:market|festival|show|workshop|activities|craft|concert)\b',
    r'\bchildren.s (?:concert|show|craft|activities|workshop)\b',
    r'\bschool holidays?\b', r'\b(?:all ages|all the family)\b',
    r'\b(?:pony rides|face painting|bouncy castle|family fun fair)\b',
)
ACTIVITY = (
    r'\bfireworks?\b', r'\bcarols?\b', r'\bchristmas lights?\b',
    r'\b(?:night|twilight|food truck|kids) market\b',
    r'\b(?:festival|fair|carnival|outdoor cinema|movie night)\b',
    r'\b(?:playground|nature play|skate park|water park)\b',
)

class Page(HTMLParser):
    def __init__(self):
        super().__init__(); self.lines=[]; self.headings=[]; self.links=[]; self.buf=[]; self.skip=0; self.link=None
    def flush(self):
        s=re.sub(r'\s+',' ',html.unescape(' '.join(self.buf))).strip(); self.buf=[]
        if s: self.lines.append(s)
        return s
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=='a' and a.get('href'): self.link={'href':a['href'],'text':[]}
        if tag in ('script','style','noscript','svg'): self.skip+=1
        if tag in ('div','p','br','li','h1','h2','h3','dt','dd','time','section','article'): self.flush()
    def handle_data(self,data):
        if not self.skip:
            self.buf.append(data)
            if self.link is not None: self.link['text'].append(data)
    def handle_endtag(self,tag):
        if tag in ('div','p','br','li','h1','h2','h3','dt','dd','time','section','article'):
            s=self.flush()
            if tag in ('h1','h2','h3') and s: self.headings.append(s)
        if tag=='a' and self.link is not None:
            self.link['text']=' '.join(self.link['text']).strip();self.links.append(self.link);self.link=None
        if tag in ('script','style','noscript','svg'): self.skip=max(0,self.skip-1)

def fetch(url, data=None, headers=None, method='GET'):
    h=headers or {'User-Agent':'Mozilla/5.0 (compatible; PerthFamilyFinder/3.3)','Accept':'text/html,application/xml'}
    with urlopen(Request(url,data=data,headers=h,method=method),timeout=30) as r:
        raw=r.read(3000001)
        if len(raw)>3000000: raise ValueError('Response too large')
        return raw.decode('utf-8','replace')

def page(url):
    p=Page();p.feed(fetch(url));p.flush();return p

def valid(url):
    u=urlparse(url);slug=u.path[len(PREFIX):].strip('/') if u.path.startswith(PREFIX) else ''
    return u.scheme=='https' and u.hostname==HOST and slug and '/' not in slug and slug!='promote-your-event'

def sitemap_urls():
    try: maps=re.findall(r'^Sitemap:\s*(\S+)',fetch(f'https://{HOST}/robots.txt'),re.I|re.M)
    except Exception: maps=[]
    todo=deque(dict.fromkeys(maps+[f'https://{HOST}/sitemap.xml']));checked=set();urls=set()
    while todo and len(checked)<20 and len(urls)<300:
        u=todo.popleft()
        if u in checked or urlparse(u).hostname!=HOST:continue
        checked.add(u)
        try:root=ET.fromstring(fetch(u))
        except Exception:continue
        for el in root.iter():
            if el.tag.split('}')[-1]!='loc' or not el.text:continue
            link=el.text.strip().split('?')[0].rstrip('/')
            if link.endswith('.xml') and urlparse(link).hostname==HOST:todo.append(link)
            elif valid(link):urls.add(link)
    print('Sitemap candidate event URLs:',len(urls),flush=True)
    return sorted(urls)

def field(lines,label):
    for i,x in enumerate(lines):
        if x.casefold()==label.casefold():return lines[i+1] if i+1<len(lines) else ''
    return ''

def dates(text):
    matches=list(DATE_RE.finditer(text))
    years=[int(m.group(3)) for m in matches if m.group(3)]
    if not years:return None
    result=[]
    for m in matches:
        try:result.append(dt.date(int(m.group(3)) if m.group(3) else years[-1],MONTHS[m.group(2).lower()],int(m.group(1))))
        except ValueError:return None
    return result[0],result[-1]

def relevant(title,description,tags):
    # Restrict evidence to the event's own fields, never the site's global nav.
    text=' '.join((title,description,tags)).lower()
    if any(re.search(p,text,re.I) for p in BLOCK):return 'excluded: adult-oriented topic'
    if any(re.search(p,text,re.I) for p in STRONG):return 'recommended'
    if any(re.search(p,title+' '+description,re.I) for p in ACTIVITY):return 'recommended'
    return 'excluded: no clear family activity'

def category(text):
    t=text.lower()
    if 'firework' in t:return 'Fireworks'
    if any(x in t for x in ('market','food truck')):return 'Food & markets'
    if any(x in t for x in ('playground','nature play')):return 'Playgrounds'
    if any(x in t for x in ('trail','hiking')):return 'Outdoor adventures'
    return 'Family events'

def extract(p,url):
    title=next((x for x in p.headings if x.lower() not in ('events calendar','discover more in stirling')),'')
    if not title:return None,'no title'
    date_text=field(p.lines,'Date');span=dates(date_text)
    if not span:return None,'no explicit full date'
    start,end=span
    if end<TODAY or start>TODAY+dt.timedelta(days=120):return None,'expired or beyond 120 days'
    venue=field(p.lines,'Address')
    if not venue or venue.lower() in ('cost','get directions','event types'):return None,'missing location'
    tags=' '.join(p.lines[p.lines.index('Event types')+1:p.lines.index('Event types')+4]) if 'Event types' in p.lines else ''
    idx=p.lines.index('Contact details') if 'Contact details' in p.lines else 0
    desc=next((x for x in p.lines[idx+1:] if len(x)>=75 and 'community events calendar showcases' not in x.lower() and 'copyright' not in x.lower() and 'emergency animal disease' not in x.lower()),'')
    if not desc:return None,'missing description'
    judgement=relevant(title,desc,tags)
    if judgement!='recommended':return None,judgement
    cost=field(p.lines,'Cost')
    return {'title':title[:250],'description':desc[:1200],'category':category(title+' '+desc),
            'location':venue[:400],'event_date':max(start,TODAY).isoformat(),
            'cost':cost[:100] if cost else None,'source_url':url},'accepted'

def save(row):
    headers={'apikey':KEY,'Content-Type':'application/json','Prefer':'resolution=ignore-duplicates,return=minimal'}
    fetch(BASE+'/rest/v1/activities?on_conflict=source_url',json.dumps([row]).encode(),headers,'POST')

def main():
    if not BASE.startswith('https://') or not KEY:
        print('Missing Supabase GitHub Actions secrets',file=sys.stderr);return 1
    queue=deque([SEED]+sitemap_urls());seen=set();reasons=Counter();writes=0;errors=0
    while queue and len(seen)<MAX_PAGES:
        url=queue.popleft()
        if url in seen or not valid(url):continue
        seen.add(url)
        try:
            p=page(url)
            for link in p.links:
                if 'next event' in link['text'].lower() or 'previous event' in link['text'].lower():
                    target=urljoin(url,link['href']).split('?')[0].split('#')[0].rstrip('/')
                    if valid(target) and target not in seen and target not in queue:queue.append(target)
            row,reason=extract(p,url);reasons[reason]+=1
            if row:
                save(row);writes+=1
                print('ACCEPT:',row['title'],'|',row['event_date'],flush=True)
            else:print('SKIP:',reason,'|',url.rsplit('/',1)[-1],flush=True)
        except HTTPError as exc:
            errors+=1;print('HTTP ERROR:',exc.code,urlparse(url).path,flush=True)
            if 'supabase.co' in str(exc.url) and exc.code in (401,403):return 1
        except (URLError,TimeoutError,ValueError) as exc:
            errors+=1;print('PAGE ERROR:',type(exc).__name__,urlparse(url).path,flush=True)
        time.sleep(0.35)
    print('SUMMARY:',len(seen),'pages;',writes,'accepted write requests;',errors,'errors; reasons:',dict(reasons),flush=True)
    if not seen or errors==len(seen):return 1
    return 0

if __name__=='__main__':sys.exit(main())
