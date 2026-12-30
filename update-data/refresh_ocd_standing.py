"""NMOCD inactive-well ranking, New Mexico OCD Permitting.
Both counties and their header checks must pass before publishing. Only
the designated OCD reports are touched. No credentials or browser state.
"""
from pathlib import Path
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import urllib.parse as url
import urllib.request as http
from http.cookiejar import CookieJar
from html.parser import HTMLParser
from collections import Counter

BASE = 'https://wwwapps.emnrd.nm.gov/OCD/OCDPermitting/Reporting/Compliance/InactiveWellList.aspx'
COUNTIES = {'25':'Lea','15':'Eddy'}
LIVE = 'ocd-standing.js'
LAST = 'ocd-standing-last-good.js'
STATUS = 'ocd-standing-status.js'
VARS = {LIVE:'NM_OCD_STANDING',LAST:'NM_OCD_STANDING_LAST_GOOD',STATUS:'NM_OCD_STANDING_STATUS'}
LIMIT=16*1024*1024

def address(code):
    return BASE+'?'+url.urlencode(dict(Production=14,County=code,ACO='Exclude',TA='Exclude'))

def utc():
    return dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

def digest(data):
    return hashlib.sha256(data).hexdigest()

def pack(filename,obj):
    return ('window.'+VARS[filename]+'='+json.dumps(obj,ensure_ascii=True,separators=(',',':'))+';\n').encode('ascii')

def verify(data):
    if data['months']!=14 or data['version']!=1 or data['exclusions']!=['ACO','TA']:
        raise ValueError('Wrong source configuration')
    dt.date.fromisoformat(data['asOf'])
    rows=data['rows']
    if len(rows)!=data['total'] or not rows:
        raise ValueError('Empty or incomplete two-county snapshot')
    seen=set()
    counts=Counter()
    names={}
    for r in rows:
        m=re.fullmatch(r'30-0(15|25)-\d{5}',r['api'])
        if not m or r['api'] in seen:
            raise ValueError('Unexpected county or duplicate API')
        seen.add(r['api'])
        counts[m.group(1)]+=1
        if not re.fullmatch(r'\d+',r['ogrid']) or not r['operator'].strip() or not r['well'].strip():
            raise ValueError('Incomplete operator or well name')
        if names.setdefault(r['ogrid'],r['operator'])!=r['operator']:
            raise ValueError('Operator names differ for a single OGRID')
        if r['last'] and not re.fullmatch(r'(0[1-9]|1[0-2])/\d{4}',r['last']):
            raise ValueError('Unexpected last production format')
    if set(counts)!=set(COUNTIES) or dict(counts)!=data['countyCounts']:
        raise ValueError('County header totals do not reconcile')
    return data

def snapshot(date,parts):
    rows=[]; counts={}; sources={}
    for code in COUNTIES:
        part=parts[code]
        if part['inactive']!=len(part['rows']) or not part['rows'] or part['inactive']>part['wells']:
            raise ValueError(COUNTIES[code]+' total does not match rows')
        if any(not r['api'].startswith('30-0'+code+'-') for r in part['rows']):
            raise ValueError('County does not match request')
        counts[code]=part['inactive']
        sources[code]={'url':address(code),'wells':part['wells'],'inactive':part['inactive'],
                       'input':part['input'],'sha256':part['sha256']}
        rows.extend(part['rows'])
    return verify({'version':1,'asOf':date,'months':14,'exclusions':['ACO','TA'],'countyCounts':counts,
                   'total':len(rows),'sources':sources,'rows':rows})

def row(r):
    return {k:r[label].strip() for k,label in [('api','API'),('operator','Operator'),('ogrid','Ogrid'),
             ('well','Well'),('last','Last Production'),('lease','Lease Type'),('surface','Surface Owner')]}

def previous(path):
    try:
        text=path.read_text('utf-8-sig').strip()
        prefix='window.'+VARS[path.name]+'='
        if text.startswith(prefix) and text.endswith(';'):
            return verify(json.loads(text[len(prefix):-1]))
    except (KeyError,ValueError,AttributeError,OSError,TypeError):
        pass
    return None

def replace(path,payload):
    path.parent.mkdir(parents=True,exist_ok=True)
    if path.is_file():
        if path.read_bytes()==payload:
            return
        name=path.name+dt.datetime.now().strftime('.bak-%Y%m%d-%H%M%S-%f-ocd-standing')
        shutil.copy2(path,path.with_name(name))
    temp=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,suffix='.tmp',prefix=path.name+'.',delete=False) as f:
            temp=Path(f.name)
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        if temp.read_bytes()!=payload:
            raise OSError('Staged snapshot did not verify')
        for i in range(8):
            try:
                os.replace(temp,path)
                break
            except PermissionError:
                if i==7:raise
                time.sleep(.45)
        if path.read_bytes()!=payload:
            raise OSError('Published snapshot did not verify')
    finally:
        if temp and temp.exists():
            temp.unlink()

def simple(value):
    return ' '.join(str(value).replace('\xa0',' ').split())

def token(value):
    return re.sub('[^a-z0-9]','',simple(value).lower())

class Report(HTMLParser):
    """OCD uses an HTML table in its Excel export."""
    def __init__(self,source):
        super().__init__(convert_charrefs=True)
        self.rows=[]; self.tr=None; self.cell=None; self.values=[]
        self.hidden=[]; self.controls=[]; self.form=''; self.select=None
        self.feed(source)
        self.close()
    def handle_starttag(self,tag,attrs):
        a={k:v or '' for k,v in attrs};name=a.get('name','')
        if tag=='form' and not self.form:self.form=a.get('action','')
        if tag=='tr':self.tr=[]
        if tag in ('td','th'):self.cell=[]
        if tag=='select':self.select=name
        if tag=='option' and self.select and 'selected' in a:
            self.hidden.append((self.select,a.get('value','')))
        if tag=='input' and name:
            ty=a.get('type','text').lower()
            if ty in ('hidden','text') or ty in ('checkbox','radio') and 'checked' in a:
                self.hidden.append((name,a.get('value','')))
            elif ty in ('submit','image','button') and 'excel' in str(a).lower():
                self.controls.append((ty,name,a.get('value','')))
        if tag=='a':
            href=a.get('href','')
            if 'excel' in str(a).lower() or 'xls' in href.lower():
                self.controls.append(('link',href,''))
    def handle_endtag(self,tag):
        if tag=='select':self.select=None
        if tag in ('td','th') and self.cell is not None and self.tr is not None:
            self.tr.append(simple(' '.join(self.cell)));self.cell=None
        if tag=='tr' and self.tr is not None:
            if any(self.tr):self.rows.append(self.tr)
            self.tr=None
    def handle_data(self,s):
        if self.cell is not None:self.cell.append(s)
        if simple(s):self.values.append(simple(s))

def load_url(opener,link,fields=None):
    split=url.urlsplit(link)
    if split.scheme!='https' or split.netloc.lower()!=url.urlsplit(BASE).netloc:
        raise ValueError('Unexpected OCD export location')
    raw=url.urlencode(fields).encode('ascii') if fields is not None else None
    with opener.open(http.Request(link,data=raw,headers={'User-Agent':'Lea-Eddy-Map/1.0 (OCD inactive-well report)'}),timeout=40) as r:
        end=r.geturl()
        body=r.read(LIMIT+1)
        if len(body)>LIMIT:raise ValueError('Oversize report')
        if '/verification/' in end.lower() or re.search(b'Human Verification Required|OCD Permitting - Verification Required|challenges.cloudflare.com/turnstile',body,re.I):
            raise ValueError('Human verification required by OCD. Automatic export blocked.')
        if url.urlsplit(end).netloc.lower()!=split.netloc or url.urlsplit(end).scheme!='https':
            raise ValueError('Unexpected OCD response location')
        if re.match(br'^(?:PK\x03\x04|\xd0\xcf)',body):
            raise ValueError('Binary spreadsheet format changed. Expected Excel HTML table.')
        try:txt=body.decode('utf-8-sig')
        except UnicodeDecodeError:txt=body.decode('cp1252')
        ident=r.headers.get('Content-Disposition','').lower()
        return body,Report(txt),end,('excel' in r.headers.get('Content-Type','').lower() or '.xls' in ident)

def pull(code):
    """Accept a direct Excel response or follow an Excel control advertised in the form."""
    opener=http.build_opener(http.HTTPCookieProcessor(CookieJar()))
    data,page,link,is_xls=load_url(opener,address(code))
    if not is_xls:
        if not page.controls:
            raise ValueError('OCD Excel export control missing')
        kind,name,value=page.controls[0]
        fields=list(page.hidden)
        post=page.form or link
        for field,val in fields:
            tail=token(field.split('$')[-1])
            if tail in ('county','ddlcounty','production','ddlproduction','aco','ta'):
                expected=code if 'county' in tail else ('14' if 'production' in tail else 'exclude')
                if val.lower()!=expected:
                    raise ValueError('OCD selection mismatch')
        if kind=='link':
            key=re.search(r"__doPostBack\(['" + '"' + r"]([^'" + '"' + r"]+)",name)
            if key:
                fields=[(n,v) for n,v in fields if n not in ('__EVENTTARGET','__EVENTARGUMENT')]
                fields.extend([('__EVENTTARGET',key[1]),('__EVENTARGUMENT','')])
            else:
                post=name
                fields=None
        elif kind=='image':
            fields.extend([(name+'.x','5'),(name+'.y','5')])
        elif kind=='submit':fields.append((name,value))
        else:raise ValueError('Unrecognized Excel control')
        data,page,link,is_xls=load_url(opener,url.urljoin(link,post),fields)
    if not is_xls:raise ValueError('Excel export did not return a spreadsheet')
    return parse_export(code,page,digest(data))

def parse_export(code,page,sha):
    keys=['API','Operator','Ogrid','Well','Lease Type','Surface Owner','Last Production']
    aliases={'wellname':'well','ogridnumber':'ogrid','apinumber':'api','lastproductiondate':'lastproduction'}
    head=None; rows=[]
    for fields in page.rows:
        cols=[aliases.get(token(x),token(x)) for x in fields]
        if all(token(k) in cols for k in keys):
            head={k:cols.index(token(k)) for k in keys}
            continue
        if not head or not any(fields):continue
        if max(head.values())>=len(fields):raise ValueError('Incomplete Excel row')
        rec=row({k:fields[i] for k,i in head.items()})
        if not rec['api'] and not rec['operator'] and not rec['well']:continue
        if not re.fullmatch(r'30-0'+code+r'-\d{5}(?:-\d{2}(?:-\d{2})?)?',rec['api']):
            raise ValueError('Invalid Excel API or wrong county')
        rec['api']=rec['api'][:12]
        rows.append(rec)
    if not head or not rows:raise ValueError('OCD Excel header or data missing')
    summary=simple(' '.join(page.values[:125]))
    def header(pattern):
        m=re.search(pattern+r'\s*[:=]?\s*([0-9][0-9,]*)',summary,re.I)
        if not m:raise ValueError('OCD report total missing or renamed')
        return int(m[1].replace(',',''))
    inactive=header(r'\b(?:total\s+)?(?:number\s+of\s+)?inactive(?:\s+wells)?')
    total=header(r'\b(?:total(?:\s+number\s+of)?\s+wells|number\s+of\s+wells|wells\s+operated)')
    return {'inactive':inactive,'wells':total,'rows':rows,'input':'OCD Excel export','sha256':sha}

def fetch():
    parts={};errors=[]
    for code in COUNTIES:
        try:parts[code]=pull(code)
        except Exception as ex:errors.append(COUNTIES[code]+': '+simple(ex)[:160])
    if errors:raise ValueError(' '.join(errors))
    # Snapshot date means the day of observation, never reassigned on a failure.
    return snapshot(dt.date.today().isoformat(),parts)

def refresh_ocd_standing(ALL_ROOTS,log):
    roots=[Path(x)/'data' for x in ALL_ROOTS if (Path(x)/'no-capable-well.js').is_file()]
    if not roots:
        log('OCD standing skipped. No panel copy in this job.')
        return 'skipped'
    stamp=utc()
    def status(d,ok,msg):
        source=previous(d/LIVE) or previous(d/LAST) or {}
        replace(d/STATUS,pack(STATUS,dict(ok=ok,checkedAt=stamp,message=msg,asOf=source.get('asOf'))))
    try:
        data=verify(fetch())
        prior={}
        for d in roots:
            old=previous(d/LIVE) or previous(d/LAST)
            if old and old['asOf']>data['asOf']:raise ValueError('Snapshot date would move backwards')
            prior[d]=old or data
        for d in roots:
            if previous(d/LIVE)!=data or not previous(d/LAST):
                replace(d/LAST,pack(LAST,prior[d]))
            replace(d/LIVE,pack(LIVE,data))
            if previous(d/LIVE)!=data:raise OSError('OCD snapshot on disk did not verify')
            status(d,True,'Both counties verified')
        msg='OCD standing ok '+data['asOf']+' '+str(data['total'])+' wells. Excel 14 months, ACO and TA excluded.'
        log(msg);return msg
    except Exception as e:
        msg=simple(e)[:360] or type(e).__name__
        for d in roots:
            try:status(d,False,msg)
            except OSError as err:log('OCD standing status write failed: '+simple(err)[:120])
        info='OCD standing kept last good snapshot: '+msg
        log(info);return info

if __name__=='__main__':
    import sys
    refresh_ocd_standing(sys.argv[1:],lambda s:print(utc(),s))
