
from explore4 import *
from formations import *
from explore3 import pooltable
import time,hashlib

def compact(p):
 return {k:v for k,v in p.items() if k!='rest'}

def normname(s):
 s=str(s or '').upper()
 s=re.sub(r'\(?\b(?:NMNM|NMLC)\s*\d+[A-Z]*\b\)?',' ',s)
 ts=re.sub(r'[^A-Z0-9]+',' ',s).split()
 return ' '.join(ts)

def name_matches(pa_names,u):
 names=[u.get('name')]
 c=g.get(str(u.get('nr')),[])
 names += [r['contract_name'] for r in c[:1]]
 for un in names:
  n=normname(un)
  core=re.sub(r'\bUNIT\b',' ',n)
  core=' '.join(core.split())
  if len(core)<3:continue
  for pn in pa_names:
   p=normname(pn)
   if p==n or p==core or p.startswith(core+' ') or (' '+core+' ') in (' '+p+' '):
    return True
 return False

g=collections.defaultdict(list)
for i,r in enumerate(rows):
 r=dict(r);r['line']=i+2
 g[(r['kind'],r['agreement'])].append(r)

if __name__=='__main__':
 t=time.time()
 lease_map={serial(f):f for f in LE}
 AL=[f for f in LE if auth(f) and f.get('geometry')]
 lg=[geom(f) for f in AL]
 tree=STRtree(lg)
 units=[f for f in A if 'UNIT AGREEMENT' in str(P(f).get('prod') or '') and auth(f)]
 ug=[geom(u) for u in units]
 # name_matches expects raw agreement index; prepare lookup
 globals()['g_kind']=g

 cases={}
 fallback_counts=C()
 for kind,fs in [('AGREEMENT',A),('PA',PA)]:
  for f in fs:
   if not auth(f):continue
   p=P(f);s=serial(f);prod=str(p.get('prod') or '')
   typ='PA' if kind=='PA' else 'CA' if 'COMMUNITIZATION' in prod else 'UNIT' if 'UNIT AGREEMENT' in prod else 'OTHER'
   v=g.get((kind,s),[])
   c={'kind':kind,'type':typ,'name':p.get('name') or '', 'source':'ONRR' if v else 'OVERLAP FALLBACK',
      'mapForm':compact(parse_agreement(p.get('frmtn'))),'leases':[]}
   if v:
    c['name']=re.sub(r'\s+',' ',v[0]['contract_name']).strip() or c['name']
    c['contractType']=v[0]['contract_type']
    active=[r for r in v if r['status']=='A']
    forms=sorted({r['pa_form_name'] for r in (active or v)})
    c['onrrForm']=compact(parse_agreement(forms[0] if len(forms)==1 else ''))
    if len(forms)>1:raise Exception('multiple formations '+s)
    for r in active:
     if r['lease_mlrs'] in lease_map:
       c['leases'].append([r['lease_mlrs'],r['line'],r['lease_agency'],r['subdivision']])
    c['mapName']=p.get('name') or ''
    c['onrrName']=re.sub(r'\s+',' ',v[0].get('contract_name') or '').strip()
    c['onrrAgreementNbr']=v[0].get('onrr_agreement_nbr') or ''
    c['legacyAgreementNbr']=v[0].get('agreement_agency_nbr') or ''
    committed=[]; seen=set()
    for r in active:
     key=(r.get('lease_mlrs') or '', r.get('lease_agency') or '', r.get('onrr_lease_nbr') or '')
     if key in seen: continue
     seen.add(key)
     committed.append({'mlrs':r.get('lease_mlrs') or '','legacy':r.get('lease_agency') or '','onrrLease':r.get('onrr_lease_nbr') or '','inMap': str(r.get('lease_in_map'))=='True'})
    c['committedLeases']=committed
    c['rows']=len(v);c['activeRows']=len(active)
   elif typ!='OTHER':
    ag=geom(f)
    if ag is not None and ag.area>0:
     for k in tree.query(ag,predicate='intersects'):
      l=lg[int(k)]
      if l is None or l.area<=0:continue
      inter=l.intersection(ag).area
      if inter>0:
       fr=inter/l.area
       if fr>=0.98:
        c['leases'].append([serial(AL[int(k)]),None,None,None,round(fr,6)])
   else:
    c['source']='NOT APPLICABLE'
   cases[s]=c
 print('cases built',time.time()-t)

 # Link PAs to parent units. This link is used only for the unit-formation bound.
 linkstats=C()
 for f in PA:
  if not auth(f):continue
  s=serial(f);c=cases[s];pg=geom(f)
  contain=[]
  for j,u in enumerate(units):
   if pg is not None and ug[j] is not None and pg.intersects(ug[j]):
    fr=pg.intersection(ug[j]).area/pg.area if pg.area else 0
    if fr>=.98:contain.append(u)
  v=g.get(('PA',s),[])
  pn=[P(f).get('name') or '']
  if v:pn.insert(0,v[0]['contract_name'])
  def matches(u):
   names=[P(u).get('name') or '']
   uv=g.get(('AGREEMENT',serial(u)),[])
   if uv:names.append(uv[0]['contract_name'])
   for un in names:
    core=' '.join(w for w in normname(un).split() if w!='UNIT')
    if len(core)<3:continue
    for x in pn:
      z=normname(x)
      if z==core or (' '+core+' ') in (' '+z+' '):return True
   return False
  parent=None;basis=''
  if len(contain)==1:
   parent=contain[0];basis='PA >=98% inside one Authorized unit'
   if matches(parent):basis+='; name agrees'
  elif len(contain)>1:
   named=[u for u in contain if matches(u)]
   if len(named)==1:
    parent=named[0];basis='PA >=98% inside multiple units; unique matching unit name'
   else:
    basis='multiple containing units unresolved'
  else:
   named=[u for u in units if matches(u)]
   if len(named)==1:
    parent=named[0];basis='unique matching unit name'
   else:basis='no parent unit identified'
  c['parent']=serial(parent) if parent else None
  c['parentBasis']=basis
  linkstats[basis]+=1
 print(linkstats)

 pools=pooltable()
 bh=load('bottom-holes.js')
 used=set()
 for e in bh.values():
  sf=e.get('sourceFields') or {}
  if sf.get('pool_idn') is not None:used.add(str(sf['pool_idn']))
  for r in e.get('bottomHoleRecords') or []:
   if r.get('pool_idn') is not None:used.add(str(r['pool_idn']))
 outpools={}
 cache={}
 for p in sorted(used):
  n=pools.get(p)
  if n not in cache:cache[n]=compact(parse_pool(n))
  q=dict(cache[n]);q['name']=n.strip() if n is not None else None
  outpools[p]=q
 print('pools',len(outpools),time.time()-t)

 data={
  'version':'2026-12-29-onrr',
  'source':'ONRR Cross-Reference Lease to Agreement Number',
  'extractSha256':hashlib.sha256(open(r'__EXTRACT__','rb').read()).hexdigest().upper(),
  'cases':cases,'pools':outpools,
  'parents':{k:sorted(ancestors(k)) for k in PARENTS}
 }
 # Remove intermediate parsing leftovers not needed at runtime.
 for p in outpools.values():p.pop('text',None)
 txt='window.NM_ONRR_HOLDING='+json.dumps(data,ensure_ascii=True,separators=(',',':'))+';\n'
 open(os.path.join(W,'onrr-holding.js'),'w',encoding='utf8',newline='\n').write(txt)
 print('bytes',len(txt),'time',time.time()-t)

