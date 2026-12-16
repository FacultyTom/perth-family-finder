#!/usr/bin/env python3
"""Perth Discovery v4.3 runtime-optimised: source-specific multi-region discovery.

Stirling: sitemap + Next event navigation. Joondalup: Date:/Locations:/Suitable for:.
Vincent: event body + trailing day/month/year, Venue:, Type:.
Subiaco: Event Date/Address/Event Category. No Google News or guessed details.
Requires existing SUPABASE_URL and SUPABASE_SECRET_KEY secrets. No pip dependencies.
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

BASE=os.getenv('SUPABASE_URL','').rstrip('/')
KEY=os.getenv('SUPABASE_SECRET_KEY','')
TODAY=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
MONTHS={m.lower():i for i,m in enumerate('January February March April May June July August September October November December'.split(),1)}
MONTHS.update({name[:3]:number for name,number in list(MONTHS.items())})
DATE_RE=re.compile(r'\b(\d{1,2})\s+('+'|'.join(sorted(MONTHS,key=len,reverse=True))+r')(?:\s*,?\s*(20\d{2}))?\b',re.I)
SOURCES=[
 dict(name='Perth', host='visitperth.com',listing='https://visitperth.com/events',prefix='/events/',seed='https://visitperth.com/events/rio-tinto-christmas-lights-trail-activation-hubs',limit=35),
 dict(name='Stirling',host='www.stirling.wa.gov.au',listing='https://www.stirling.wa.gov.au/attractions-and-recreation/arts-and-events/events-calendar',prefix='/attractions-and-recreation/arts-and-events/events-calendar/',seed='https://www.stirling.wa.gov.au/attractions-and-recreation/arts-and-events/events-calendar/city-of-stirling-christmas-lights-2026',limit=35),
 dict(name='Joondalup',host='www.joondalup.wa.gov.au',listing='https://www.joondalup.wa.gov.au/whats-on/events-calendar',prefix='/whats-on/events-calendar/',seed=None,limit=35),
 dict(name='Vincent',host='www.vincent.wa.gov.au',listing='https://www.vincent.wa.gov.au/events/',prefix='/events/',seed=None,limit=25),
 dict(name='Subiaco',host='www.subiaco.wa.gov.au',listing='https://www.subiaco.wa.gov.au/see-do/good-to-know/events/',prefix='/see-do/good-to-know/events/',seed=None,limit=25),
]
BLOCK=[r'\bwills?\b.{0,40}\bestate\b',r'\bretired blokes?\b',r'\bseniors? (?:club|only|program)\b',r'\btransforming your verge\b',r'\bwaterwise gardening\b',r'\bjustice of the peace\b',r'\b(?:adults? only|18\+|business networking)\b',r'\bprobate\b',r'\baged care\b',r'\b(?:council meeting|briefing session|annual general meeting of electors)\b',r'\b(?:under five|under 5|baby rhymetime|babies only)\b']
STRONG=[r'\bfamil(?:y|ies)[ -]friendly\b',r'\bfamilies and children\b',r'\bfor (?:kids|children|families|teens)\b',r'\bkids? (?:market|festival|show|workshop|activities|craft|concert)\b',r'\bschool holidays?\b',r'\ball ages\b',r'\b(?:pony rides|face painting|family fun fair)\b',r'\bsuitable for\s*:?\s*(?:families|children|all ages|youth)\b',r'\bages?\s*(?:6|7|8|9|10|11|12|13)\s*\+?\b']
ACTIVITY=[r'\bfireworks?\b',r'\bcarols?\b',r'\bchristmas lights?\b',r'\b(?:food truck|twilight|night|kids) market\b',r'\b(?:festival|carnival|outdoor cinema|movie night|playground|nature play|skate park)\b']

class Page(HTMLParser):
 def __init__(self):
  super().__init__();self.lines=[];self.headings=[];self.links=[];self.buf=[];self.skip=0;self.link=None
 def flush(self):
  s=re.sub(r'\s+',' ',html.unescape(' '.join(self.buf))).strip();self.buf=[]
  if s:self.lines.append(s)
  return s
 def handle_starttag(self,tag,attrs):
  a=dict(attrs)
  if tag=='a' and a.get('href'):self.link={'href':a['href'],'text':[]}
  if tag in ('script','style','noscript','svg'):self.skip+=1
  if tag in ('div','p','br','li','h1','h2','h3','dt','dd','time','section','article'):self.flush()
 def handle_data(self,data):
  if not self.skip:
   self.buf.append(data)
   if self.link is not None:self.link['text'].append(data)
 def handle_endtag(self,tag):
  if tag in ('div','p','br','li','h1','h2','h3','dt','dd','time','section','article'):
   s=self.flush()
   if tag in ('h1','h2','h3') and s:self.headings.append(s)
  if tag=='a' and self.link is not None:
   self.link['text']=' '.join(self.link['text']).strip();self.links.append(self.link);self.link=None
  if tag in ('script','style','noscript','svg'):self.skip=max(0,self.skip-1)

def fetch(url,data=None,headers=None,method='GET'):
 h=headers or {'User-Agent':'Mozilla/5.0 (compatible; PerthFamilyFinder/4.1)','Accept':'text/html,application/xml'}
 with urlopen(Request(url,data=data,headers=h,method=method),timeout=9) as r:
  raw=r.read(3000001)
  if len(raw)>3000000:raise ValueError('Response exceeds 3MB')
  return raw.decode('utf-8','replace')
def page(url):
 p=Page();p.feed(fetch(url));p.flush();return p

def valid(src,url):
 u=urlparse(url)
 if u.scheme!='https' or u.hostname!=src['host'] or not u.path.startswith(src['prefix']):return False
 tail=u.path[len(src['prefix']):].strip('/')
 if not tail or tail in ('promote-your-event','general','dont-miss','what-s-on') or any(x in tail for x in ('/search','/filter')):return False
 if src['name']=='Vincent':return bool(re.search(r'/\d+$',tail))
 return '/' not in tail

def links(src,p,current):
 out=[]
 for a in p.links:
  u=urljoin(current,a['href']).split('?')[0].split('#')[0].rstrip('/')
  if valid(src,u) and u not in out:out.append(u)
 return out

def sitemap(src):
 try:maps=re.findall(r'^Sitemap:\s*(\S+)',fetch('https://'+src['host']+'/robots.txt'),re.I|re.M)
 except Exception:maps=[]
 queue=deque(dict.fromkeys(maps+['https://'+src['host']+'/sitemap.xml']));seen=set();found=set()
 while queue and len(seen)<4 and len(found)<100:
  u=queue.popleft()
  if u in seen or urlparse(u).hostname!=src['host']:continue
  seen.add(u)
  try:root=ET.fromstring(fetch(u))
  except Exception:continue
  for node in root.iter():
   if node.tag.split('}')[-1]!='loc' or not node.text:continue
   loc=node.text.strip().split('?')[0].rstrip('/')
   if loc.endswith('.xml') and urlparse(loc).hostname==src['host']:queue.append(loc)
   elif valid(src,loc):found.add(loc)
 return sorted(found)

def field(lines,label):
 for i,s in enumerate(lines):
  if s.casefold().rstrip(':')==label.casefold().rstrip(':'):return lines[i+1] if i+1<len(lines) else ''
  m=re.match(r'^'+re.escape(label)+r'\s*:\s*(.+)$',s,re.I)
  if m:return m.group(1)
 return ''

def parse_dates(text):
 matches=list(DATE_RE.finditer(text));years=[int(m.group(3)) for m in matches if m.group(3)]
 if not years:return None
 out=[]
 for m in matches:
  try:out.append(dt.date(int(m.group(3)) if m.group(3) else years[-1],MONTHS[m.group(2).lower()],int(m.group(1))))
  except ValueError:return None
 return out[0],out[-1]

def category(text):
 t=text.lower()
 if 'firework' in t:return 'Fireworks'
 if 'market' in t or 'food truck' in t:return 'Food & markets'
 if 'playground' in t or 'nature play' in t:return 'Playgrounds'
 if 'trail' in t or 'hiking' in t:return 'Outdoor adventures'
 return 'Family events'

def extract(src,p,url):
 name=src['name'];lines=p.lines
 title=next((x for x in p.headings if x.lower() not in ('events calendar','events','discover more in stirling',"what's on",'general','all events','in this section')),'')
 if not title:return None,'no title'
 if name=='Perth':
  date_text=field(lines,'When') or field(lines,'Date')
  if not parse_dates(date_text):
   date_text=next((x for x in lines if DATE_RE.search(x) and re.search(r'20\d{2}',x)),'')
  location=field(lines,'Location') or field(lines,'Venue')
  cost=field(lines,'Tickets') or field(lines,'Price')
 elif name=='Stirling':
  date_text=field(lines,'Date');location=field(lines,'Address');cost=field(lines,'Cost')
 elif name=='Joondalup':
  date_text=field(lines,'Date');location=field(lines,'Locations') or field(lines,'Location');cost=field(lines,'Cost')
  suitable=field(lines,'Suitable for')
  if re.search(r'\badults?\b',suitable,re.I) and not re.search(r'\b(?:families|children|all ages)\b',suitable,re.I):return None,'adult audience'
 elif name=='Vincent':
  # Vincent uses an event information block at the bottom of the detail page.
  # Example: "Wednesday 16 December 2026", "Venue:", "Free", "Type: General".
  date_text=field(lines,'Date') or field(lines,'When')
  if not parse_dates(date_text):
   candidates=[x for x in lines if DATE_RE.search(x) and re.search(r'20\d{2}',x)]
   date_text=candidates[-1] if candidates else ''
  location=field(lines,'Venue') or field(lines,'Location') or field(lines,'Address')
  cost=field(lines,'Cost')
 elif name=='Subiaco':
  date_text=field(lines,'Event Date');location=field(lines,'Address');cost=field(lines,'Event Cost')
 else:return None,'unsupported source'
 dates=parse_dates(date_text)
 if not dates:return None,'missing full date'
 start,end=dates
 if end<TODAY or start>TODAY+dt.timedelta(days=120):return None,'outside date window'
 if not location or location.lower() in ('cost','time','get directions','event types','location','event date') or len(location)<5:return None,'missing location'
 try:idx=lines.index(title)
 except ValueError:idx=0
 text=lines[idx:]
 desc=next((s for s in text if len(s)>=70 and s!=title and not s.lower().startswith(("if you're looking",'the city of','contact details','copyright','this events calendar'))),'')
 if not desc:return None,'missing description'
 tags=' '.join(text[:35]);context=(title+' '+desc+' '+tags).lower()
 # Adult and seniors events are valid in v4.
 # A verified event date, location and description are required, not family keywords.
 return {'title':title[:250],'description':desc[:1200],'category':category(title+' '+desc),'location':location[:400],
         'event_date':start.isoformat(),'start_at':start.isoformat(),'cost':cost[:100] if cost else None,'source_url':url,
         'themes':[x for x,words in {'Christmas':['christmas','santa','festive','carol'],'Lights':['light trail','light display'],'Markets':['market'],'Carols':['carol']}.items() if any(w in context for w in words)],
         'audiences':[x for x,words in {'Seniors':['seniors','older adults'],'Older Kids':['family','children','kids'],'Teens':['teens']}.items() if any(w in context for w in words)],
         'source_name':name,'council':('Town of Cambridge' if name=='Cambridge' else 'City of '+name),'region':'Perth CBD' if name=='Perth' else None,'status':'confirmed'},'accepted'

def save(row):
 h={'apikey':KEY,'Content-Type':'application/json','Prefer':'resolution=ignore-duplicates,return=minimal'}
 fetch(BASE+'/rest/v1/activities?on_conflict=source_url',json.dumps([row]).encode(),h,'POST')

def run_source(src):
 reasons=Counter();errors=0;writes=0
 try:
  p=page(src['listing']);candidates=links(src,p,src['listing'])
  if len(candidates)<10 and src['name']!='Perth':candidates+=sitemap(src)
 except Exception as exc:
  print(src['name'],'listing error:',type(exc).__name__,str(exc)[:100],flush=True);return 0,1
 queue=deque(dict.fromkeys(([src['seed']] if src['seed'] else [])+candidates));seen=set()
 print(src['name'],'initial candidate URLs:',len(queue),flush=True)
 while queue and len(seen)<src['limit']:
  url=queue.popleft()
  if url in seen or not valid(src,url):continue
  seen.add(url)
  try:
   p=page(url)
   if src['name']=='Stirling':
    for a in p.links:
     if 'next event' in a['text'].lower() or 'previous event' in a['text'].lower():
      target=urljoin(url,a['href']).split('?')[0].split('#')[0].rstrip('/')
      if valid(src,target) and target not in seen and target not in queue:queue.append(target)
   row,reason=extract(src,p,url);reasons[reason]+=1
   if row:
    save(row);writes+=1;print('ACCEPT',src['name'],row['title'],'|',row['event_date'],flush=True)
   elif reason=='missing full date' and reasons[reason]<=3:
    print('DATE DIAGNOSTIC',src['name'],urlparse(url).path,'|',[(x[:90]) for x in p.lines if DATE_RE.search(x)][:5],flush=True)
  except HTTPError as exc:
   errors+=1;print('HTTP ERROR',src['name'],exc.code,urlparse(url).path,flush=True)
   if 'supabase.co' in str(exc.url) and exc.code in (401,403):raise
  except (URLError,TimeoutError,ValueError) as exc:
   errors+=1;print('PAGE ERROR',src['name'],type(exc).__name__,flush=True)
  time.sleep(.08)
 print('SOURCE SUMMARY',src['name'],len(seen),'checked',writes,'accepted requests',errors,'errors',dict(reasons),flush=True)
 return writes,errors

def main():
 if not BASE.startswith('https://') or not KEY:
  print('Missing SUPABASE_URL or SUPABASE_SECRET_KEY',file=sys.stderr);return 1
 total=0;errors=0
 for src in SOURCES:
  try:a,b=run_source(src);total+=a;errors+=b
  except HTTPError as exc:
   print('Database authorization failure:',exc.code,file=sys.stderr);return 1
  time.sleep(.2)
 print('TOTAL SUMMARY:',total,'accepted write requests (duplicates possible);',errors,'source/page errors',flush=True)
 return 0
if __name__=='__main__':sys.exit(main())
