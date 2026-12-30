
import json,csv,collections,os,re,xml.etree.ElementTree as ET
B=r'__MAP_ROOT__'
W=r'__WORK__'
def load(name):
 s=open(os.path.join(B,'data',name),encoding='utf-8-sig').read()
 i=s.find('{"') 
 m=re.search(r'=\s*(?=[{\[])',s)
 if not m: m=re.search(r'["\']?[A-Z_]+',s)
 obj,end=json.JSONDecoder().raw_decode(s[m.end():])
 return obj
rows=list(csv.DictReader(open(r'__EXTRACT__',encoding='utf-8-sig',newline='')))
A=load('agreements.js')['features']; LE=load('leases.js')['features']; PA=load('participating.js')['features']
C=collections.Counter
def P(f): return f['properties']
def auth(f): return str(P(f).get('disp') or '').strip().lower()=='authorized'
def serial(f): return str(P(f).get('nr') or '')
