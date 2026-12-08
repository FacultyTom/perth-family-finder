#!/usr/bin/env python3
"""Collect potential Perth family activity announcements, not verified event listings."""
import os, json, re, time, hashlib, urllib.parse, urllib.request, xml.etree.ElementTree as ET
from datetime import datetime, timezone

BASE=os.environ['SUPABASE_URL'].rstrip('/')
KEY=os.environ['SUPABASE_SECRET_KEY']
QUERIES={
 'Fireworks':'Perth WA fireworks family event',
 'Food & markets':'Perth WA food trucks night markets family',
 'Playgrounds':'Perth WA new playground opening nature play',
 'Family events':'Perth WA free family festival kids weekend',
 'Outdoor adventures':'Perth WA new park family attraction opening',
}
# Keep this intentionally conservative: source articles are leads, not confirmed event dates.
ALLOW=('perth','stirling','scarborough','karrinyup','joondalup','wanneroo','western australia','wa ','subiaco','fremantle','south perth','gosnells','burswood','playground','food truck','firework')
HEAD={'apikey':KEY,'Authorization':'Bearer '+KEY,'Content-Type':'application/json'}
def request(url,method='GET',body=None,extra=None):
 data=json.dumps(body).encode() if body is not None else None
 headers={**HEAD,**(extra or {})}
 with urllib.request.urlopen(urllib.request.Request(url,data=data,headers=headers,method=method),timeout=25) as r:
  content=r.read()
  return json.loads(content) if content else None

def get_items(q):
 rss='https://news.google.com/rss/search?q='+urllib.parse.quote(q+' when:14d')+'&hl=en-AU&gl=AU&ceid=AU:en'
 with urllib.request.urlopen(urllib.request.Request(rss,headers={'User-Agent':'PerthFamilyFinder/1.0'}),timeout=25) as r:
  doc=ET.fromstring(r.read())
 for item in doc.findall('./channel/item')[:15]:
  title=(item.findtext('title') or '').strip(); link=(item.findtext('link') or '').strip()
  if title and link and any(w in (title+' '+q).lower() for w in ALLOW): yield title,link

def main():
 count=0
 for category,q in QUERIES.items():
  try:
   for title,link in get_items(q):
    # Google News may surface duplicates; the database uniqueness constraint is the final guard.
    uid=hashlib.sha256(link.encode()).hexdigest()
    row={'title':title[:250],'description':'Discovery lead from a recent news search. Check the source for the actual date, location, age suitability and price before planning.','category':category,'source_url':link,'cost':None,'event_date':None}
    try:
     request(BASE+'/rest/v1/activities?on_conflict=source_url','POST',[row],{'Prefer':'resolution=ignore-duplicates,return=minimal'})
     count+=1
    except Exception as exc: print('Insert issue:',str(exc)[:300])
  except Exception as exc: print('Feed issue:',category,str(exc)[:300])
  time.sleep(1)
 print('Processed up to',count,'candidate discovery leads. These are NOT verified events.')
if __name__=='__main__': main()
