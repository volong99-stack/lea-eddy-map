
import re,collections

# Canonical formation -> explicit aliases. Matching is by whole tokens, never arbitrary substrings.
ALIASES = {
 'BONE SPRING': r"BONE SPRINGS?|BONE SRPING|BONESPRINGS?|BONES PRING|BONE PRING|BON SPRINGS?|BONR SPRING|BONES SPRING|BONE SPGS?|BONE SPRIN?|BONE SP|BSPG|BS|BONE SPRNG|BONE SPR",
 'WOLFCAMP': r"WOLF ?CAMPS?|WOLFCAM|WOLFCMP|WOLFCP|WOLFCA|WOLF|WLFCMP|WLFCAMP|WLFCP|WLFC|WLFCM|WLFMP|WLCMP|WLCP|WFCMP|WCAMP|WCAP|WCMP|WCAP|WC|WOLF.?CAMP|WOLFC|WOFCAMP",
 'WOLFBONE': r"WOLF ?BONE",
 'AVALON': r"AVALON",
 'DELAWARE': r"DALAWARE|DELAWARE|DELWARE|DELAWAR|DEL MT|DELMTS|DLRM|DLWR|DEL",
 'BRUSHY CANYON': r"BRUSHY ?CANYON|BRUSHY",
 'CHERRY CANYON': r"CHERRY ?CANYON|CHERRY",
 'BELL CANYON': r"BELL ?CANYON",
 'MORROW': r"MORROW|MORRW|MRROW|MRROW|MRRWO|MRW|MRRW|MRW|MROW|MORRO|MORR|MORW|MORO|MARROW|MORRW|MOR|MRRW|MRRWW|MRR",
 'ATOKA': r"ATOKA|ATOK|ATKA|ATK|AKOK",
 'STRAWN': r"STRAWNS?|STRAW|STRA|STRWN|STRN|STRW|STWN|STR|SRAUN|STAW|SRN",
 'CISCO': r"CISCO|CSCO|CISC|CSC|CIS|CISCO GROUP|SCS",
 'CANYON': r"CANYON|CANY|CNYN|CYN|CNY|CANYON REEF|ANYN",
 'PENNSYLVANIAN': r"PENNSYLVANIANS?|PENNSYLVAN|PENNSYLVA|PENNSYLV|PENNSYL|PENN|PNNSLV|PENNS",
 'UPPER PENNSYLVANIAN': r"(?:UPPER|UPR|UP|U) (?:PENNSYLVANIAN|PENN|PEN)|UPRP",
 'LOWER PENNSYLVANIAN': r"(?:LOWER|LWR|LOW|L) (?:PENNSYLVANIAN|PENN)",
 'MIDDLE PENNSYLVANIAN': r"(?:MIDDLE|MID) (?:PENNSYLVANIAN|PENN)",
 'PERMO PENNSYLVANIAN': r"PERMO ?PENNS?|PERMO ?PENNSYLVANIAN|PERM ?PENN?|PER ?PENN?",
 'MISSISSIPPIAN': r"MISSISSIPPIANS?|MISSISSIP|MISS|MSSP|MISSSP",
 'CHESTER': r"CHESTER|CHSTER|CHSTR|CHST|CSTR",
 'YESO': r"YESOS?",
 'GLORIETA': r"GLORIETA|GLOIRIETA|GLORIET A|GLORIETTA|GLORETTIA|GLOREITA|GLORIET|GLOR",
 'YATES': r"YATES|YATE|YTS|YTES",
 'SEVEN RIVERS': r"SEVEN RIVERS?|SEVEN R|7 ?RIVERS?|7 ?RVRS?|7 ?RVS|7 ?RVR|7 ?RIV|7 ?RS|7 ?R|SVNRV|S RVERS",
 'TANSILL': r"TANSILL|TANS|TAN",
 'QUEEN': r"QUEENS?|QUENN|QUEE|QUEEN|QUEN|QN",
 'GRAYBURG': r"GRAYBURG|GREYBURG|GRAYBERG|GRAYGURG|GRGB|GRYB|GRYB",
 'SAN ANDRES': r"SAN ?ANDRES|SAN ?ANDRE|SANAN|SADR|SANADRES",
 'BLINEBRY': r"BLINEBRY|BLINEBERRY|BLINBERY|BLNBRY|BLBR|BLI|BLINB|BLINBRY|BLNIEBRY",
 'TUBB': r"TUBBS?",
 'DRINKARD': r"DRINKARD|DRINKHARD|DRINKA|DRNKRD|DRKD|DRINK",
 'PADDOCK': r"PADDOCKS?",
 'ABO': r"ABO",
 'PENROSE': r"PENROSE|PREMROSE",
 'DEVONIAN': r"DEVONIAN|DVNN|DEV",
 'SILURIAN': r"SILURIAN|SILURO",
 'ORDOVICIAN': r"ORDOVICIAN",
 'FUSSELMAN': r"FUSSELMAN|FUSSELMANN",
 'ELLENBURGER': r"ELLENBURGER|ELLENBERGER|ELLENBURG|ELBG",
 'SIMPSON': r"SIMPSON",
 'MCKEE': r"MCKEE|MC KEE",
 'MONTOYA': r"MONTOYA",
 'AUSTIN': r"AUSTIN",
 'BARNETT': r"BARNETT",
 'CAPITAN': r"CAPITAN",
 'SANTA ROSA': r"SANTA ROSA",
 'SALADO': r"SALADO",
 'GALLUP': r"GALLUP",
 'GRANITE WASH': r"GRANITE WASH",
}

# Combined aliases
COMBINED = {
 'MORROWATOKASTRAWN':['MORROW','ATOKA','STRAWN'],
 'BLINEBRYTUBBDRINKARD':['BLINEBRY','TUBB','DRINKARD'],
 'BLIN TUB DRK':['BLINEBRY','TUBB','DRINKARD'],
 'CSCN':['CISCO','CANYON'],
 'UP LOW PENN':['UPPER PENNSYLVANIAN','LOWER PENNSYLVANIAN'],
 'CISCO CYN':['CISCO','CANYON'],
}

# Shorter codes are accepted only inside known commingled well-pool names.
WELL_EXTRA = {
 'SR':'SEVEN RIVERS','Q':'QUEEN','QU':'QUEEN','G':'GRAYBURG','GB':'GRAYBURG','SA':'SAN ANDRES',
 'DR':'DRINKARD','TU':'TUBB','T':'TUBB','PAD':'PADDOCK','GL':'GLORIETA','FUS':'FUSSELMAN',
 'MON':'MONTOYA','SIMP':'SIMPSON','ELL':'ELLENBURGER','SIL':'SILURIAN'
}

PARENTS = {
 'PENROSE': {'QUEEN'},
 'BRUSHY CANYON': {'DELAWARE'},
 'CHERRY CANYON': {'DELAWARE'},
 'BELL CANYON': {'DELAWARE'},
 'AVALON': {'BONE SPRING'},
 'CISCO': {'PENNSYLVANIAN','UPPER PENNSYLVANIAN'},
 'CANYON': {'PENNSYLVANIAN','UPPER PENNSYLVANIAN'},
 'STRAWN': {'PENNSYLVANIAN'},
 'ATOKA': {'PENNSYLVANIAN'},
 'MORROW': {'PENNSYLVANIAN','LOWER PENNSYLVANIAN'},
 'UPPER PENNSYLVANIAN': {'PENNSYLVANIAN'},
 'LOWER PENNSYLVANIAN': {'PENNSYLVANIAN'},
 'MIDDLE PENNSYLVANIAN': {'PENNSYLVANIAN'},
 'PADDOCK': {'YESO'},
 'BLINEBRY': {'YESO'},
 'TUBB': {'YESO'},
 'DRINKARD': {'YESO'},
 'CHESTER': {'MISSISSIPPIAN'},
}

def ancestors(f):
 out=set(); todo=list(PARENTS.get(f,()))
 while todo:
  x=todo.pop()
  if x not in out:
   out.add(x);todo.extend(PARENTS.get(x,()))
 return out

# A pattern is a regex over normalized tokens. Build one combined regex, longest first.
patterns=[]
for canon,als in ALIASES.items():
 parts=[]; depth=0; cur=''
 for ch in als:
  if ch=='(':depth+=1
  if ch==')':depth-=1
  if ch=='|' and depth==0:
   parts.append(cur);cur=''
  else:cur+=ch
 parts.append(cur)
 for a in parts:patterns.append((a,[canon]))
for a,cs in COMBINED.items():patterns.append((a,cs))
patterns.sort(key=lambda x:len(x[0]),reverse=True)
compiled=[(re.compile(r'(?:'+a+r')(?= |$)'),cs) for a,cs in patterns]
compiled_well=[(re.compile(re.escape(a)+r'(?= |$)'),[c]) for a,c in WELL_EXTRA.items()]
code_map={}
for a,cs in patterns:
 if re.fullmatch(r'[A-Z]+',a) and len(cs)==1:code_map[a]=cs[0]

def make_index(pats):
 exact=collections.defaultdict(dict); prefixes=collections.defaultdict(list)
 for p,cs in pats:
  src=p.pattern[3:-len(')(?= |$)')]
  if re.fullmatch(r'[A-Z0-9 ]+',src):
   exact[src.split()[0]][src]=cs
  else:
   prefixes['*'].append((p,cs))
 return exact,prefixes

IDX=make_index(compiled)
WIDX=make_index(compiled_well)
print('regex patterns',len(IDX[1]['*']))

def lookup(ts,i,idx):
 exact,prefixes=idx
 best=None
 d=exact.get(ts[i])
 if d:
  for n in range(1,min(6,len(ts)-i)+1):
   z=' '.join(ts[i:i+n])
   if z in d:best=(z,d[z])
 tail=' '.join(ts[i:i+6])
 for p,cs in prefixes['*']:
  m=p.match(tail)
  if m and (best is None or len(m.group(0))>len(best[0])):best=(m.group(0),cs)
 return best

DIRS=r"(?:NORTH|SOUTH|EAST|WEST|NORTHEAST|NORTHWEST|SOUTHEAST|SOUTHWEST|NORTHEASTERN|SOUTHWWEST|NE|NW|SE|SW|N|S|E|W|MID|CENTRAL)"

def tokens(s):
 s=str(s or '').upper().replace('’',"'")
 s=re.sub(r'/A/|/B/|/C/|/D/|/E/|/F/', ' ',s)
 s=re.sub(r'\bB\.S\.', ' BS ',s)
 s=re.sub(r'\bC\.CYN\b',' CISCO CANYON ',s)
 s=re.sub(r'\bU/PENN\b',' UPPER PENN ',s)
 s=re.sub(r'[^A-Z0-9]+',' ',s)
 toks=s.split()
 out=[]
 for t in toks:
  m=re.fullmatch(r'([A-Z]+)(\d{2})',t)
  if m and m.group(1) in code_map and len(m.group(1))>=3:t=m.group(1)
  elif re.fullmatch(r'CSC0?0?2',t):t='CSCO'
  out.append(t)
 return out

def parse_tokens(s,well=False):
 ts=tokens(s)
 found=[]; rest=[]; i=0
 while i<len(ts):
  best=lookup(ts,i,IDX)
  if well and extra_context(ts):
   b2=lookup(ts,i,WIDX)
   if b2 and (best is None or len(b2[0])>len(best[0])):best=b2
  if best:
   txt,cs=best
   n=len(txt.split())
   sub=''
   if i>0:
    prev=ts[i-1]
    sub={'UPPER':'UPPER','UPR':'UPPER','UP':'UPPER','LOWER':'LOWER','LWR':'LOWER','MIDDLE':'MIDDLE'}.get(prev,'')
   for c in cs:
    f={'f':c}
    if sub and c not in ('UPPER PENNSYLVANIAN','LOWER PENNSYLVANIAN','MIDDLE PENNSYLVANIAN','PERMO PENNSYLVANIAN'):
      f['sub']=sub
    if f not in found:found.append(f)
   i+=n
  else:
   rest.append(ts[i]);i+=1
 return found,rest

def extra_context(ts):
 s=' '.join(ts)
 return any(x in s for x in [
 'SR Q','Q G SA','RVS','RVRS','7RS','GB','BLI','DEV FUS','QU GB','GRGB'
 ]) or s in ('SA YESO',) or bool(re.search(r'\b(GL|SA) YESO\b',s)) or 'GRAYBURG SA' in s or 'SA' in ts and any(t in ts for t in ('YESO','GRAYBURG','GREYBURG'))

def parse_agreement(s):
 raw=str(s or '').strip()
 u=re.sub(r'\s+',' ',raw.upper())
 res={'raw':raw,'formations':[],'all':False,'kind':'named','excluded':[],'rest':[]}
 if not u:
  res['kind']='unknown';return res
 if re.fullmatch(r'ALL(?: FORMATIONS?| FORMS?\.?| FMNS)?',u):
  res['all']=True;res['kind']='all';return res
 ex=re.search(r'\(?\bEXCLUDING\b([^)]*)\)?',u)
 if ex:
  exp=ex.group(1)
  ef,_=parse_tokens(exp)
  for f in ef:
   if f['f']=='BONE SPRING' and 'LIME' in exp:f=dict(f,sub='LIME')
   res['excluded'].append(f)
  u=(u[:ex.start()]+' '+u[ex.end():]).strip()
 # Depth / stratigraphic bounds: do not read the boundary marker as the included formation.
 if re.search(r'\b(UNDER|BELOW|ABOVE|SURFACE|DEPTH|DEEPER|SHALLOWER|FT|FEET)\b',u) or re.search(r'\bTO\b',u):
  fs,rest=parse_tokens(u)
  res['kind']='interval';res['bounds']=fs;res['rest']=rest
  return res
 # Remove participating-area identifiers at the end, preserving formation names.
 u=re.sub(r'\bPA\b.*$',' ',u)
 # Remove list-leading or revision labels.
 u=re.sub(r'\b(?:\d+(?:ST|ND|RD|TH))\s*(?:REV|RV|R|EXPA|EXPANSION)?\b',lambda m:' ' if 'BONE SPRING' not in u[m.end():m.end()+13] else m.group(0),u)
 fs,rest=parse_tokens(u)
 for f in fs:
  if f['f']=='BONE SPRING' and re.search(r'\bBONE ?SPRINGS? LIME\b',u):f['sub']='LIME'
 res['formations']=fs;res['rest']=rest
 if not fs:res['kind']='unknown'
 return res

def parse_pool(name):
 if name is None:return {'formations':[],'text':'','rest':[],'status':'missing pool'}
 n=str(name).strip()
 if ';' in n:
  parts=n.split(';')
  text=';'.join(parts[1:]).strip()
 else:text=n
 u=text.upper()
 # In wildcat pool names, leading WC means wildcat, not Wolfcamp.
 if re.match(r'^WC[\s:;-]',u) and not re.match(r'^WC\s*,',u):
   # WC, WEST and WC (GAS) are Wolfcamp; WC followed by location identifiers is wildcat.
   if re.match(r'^WC[\s:-]',u):
    if not re.match(r'^WC\s*\(',u):
      u=re.sub(r'^WC[\s:-]*','',u)
 elif u.startswith('WC-') or re.match(r'^WC\d',u):
   u=re.sub(r'^WC-?','',u)
 if re.search(r'\bDO NOT USE\b',u):
   return {'formations':[],'text':text,'rest':[],'status':'pool marked do not use'}
 # Drop geographic suffixes introduced by a comma.
 segs=u.split(',')
 kept=[segs[0]]
 for seg in segs[1:]:
   z=seg.strip()
   if re.match('^'+DIRS+r'(?:\b|\s|\(|,|$)',z):continue
   kept.append(seg)
 u=' '.join(kept)
 # Remove fluid / abandoned suffixes.
 u=re.sub(r'\((?:GAS|OIL|O|G|ASSOC|ASSOCIATED|PRO GAS|PRORATED GAS)[^)]*\)?',' ',u)
 u=re.sub(r'\bABOL[A-Z]*\b',' ',u)
 fs,rest=parse_tokens(u,well=True)
 for f in fs:
  if f['f']=='BONE SPRING' and re.search(r'\bBONE ?SPRINGS? LIME\b',u):f['sub']='LIME'
 return {'formations':fs,'text':text,'rest':rest,'status':'ok' if fs else 'unrecognized'}
