
from explore3 import *
from shapely.geometry import shape
from shapely.strtree import STRtree
from shapely.validation import make_valid

def geom(f):
 g=f.get('geometry')
 if not g:return None
 s=shape(g)
 if not s.is_valid:s=make_valid(s)
 return s

def unitname(s):
 s=str(s or '').upper()
 s=re.sub(r'\(?\b(?:NMNM|NMLC|NM)\s*\d+[A-Z]*\b\)?',' ',s)
 return re.sub(r'[^A-Z0-9]+',' ',s).strip()

if __name__=='__main__':
 g=collections.defaultdict(list)
 for r in rows:g[r['agreement']].append(r)
 aa=[f for f in A if auth(f)]
 print('dates future or odd')
 from datetime import datetime
 ds=C()
 for r in rows:
  try:
   d=datetime.strptime(r['eff_date'],'%m/%d/%Y')
   if d>datetime(2026,12,29):ds['future']+=1
  except:ds[r['eff_date']]+=1
 print(ds)
 for label,cond in [
 ('lease in map',lambda r:r['lease_in_map']=='True'),
 ('active lease in map',lambda r:r['lease_in_map']=='True' and r['status']=='A'),
 ('nonzero',lambda r:float(r['area_pct'] or 0)>0),
 ('active',lambda r:r['status']=='A'),
 ('comm/sunt',lambda r:r['contract_type'] in ('COMM','SUNT')),
 ]:
  fs=[f for f in aa if any(cond(r) for r in g.get(serial(f),[]))]
  print(label,len(fs))
 print('inactive only')
 for k,v in g.items():
  if not any(r['status']=='A' for r in v):
   f=next(f for f in A+PA if serial(f)==k);print(k,P(f)['prod'],P(f)['disp'],len(v))
 print('zero area',sum(float(r['area_pct'])==0 for r in rows))
 print('duplicate rows',len(rows)-len({tuple(r.values()) for r in rows}))
 print('geometry missing',[ (serial(f),P(f)['prod']) for f in aa if not f.get('geometry')])

 # Find subsets reconciling 3682
 covered=[f for f in aa if serial(f) in g]
 # Compare each property distributions not feasible fully
 print('blank onrr',[(k,len(v)) for k,v in g.items() if not any(r['pa_form_name'].strip() for r in v)][:10])

 units=[f for f in A if 'UNIT AGREEMENT' in str(P(f).get('prod'))]
 AU=[f for f in units if auth(f)]
 am={serial(f):f for f in A}
 stats=C()
 for f in PA:
  if not auth(f):continue
  pg=geom(f)
  containing=[]
  for u in AU:
   ug=geom(u)
   if pg and ug and pg.intersects(ug):
    fr=pg.intersection(ug).area/pg.area if pg.area else 0
    if fr>=.98:containing.append(u)
  v=g.get(serial(f),[])
  cn=unitname(v[0]['contract_name']) if v else ''
  raw=v[0]['pa_form_name'] if v else ''
  print(serial(f),'|',cn,'|',raw.strip(),'| map',repr(P(f).get('name')),repr(P(f).get('frmtn')),'| units:',
   [(serial(u),P(u).get('name'),P(u).get('frmtn'), sorted({(r['contract_name'].strip(),r['pa_form_name'].strip()) for r in g.get(serial(u),[])})) for u in containing])
