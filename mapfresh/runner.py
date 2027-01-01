"""Native background checker. Never accept a URL, path or payload from the browser."""
import concurrent.futures as futures
from contextlib import contextmanager
from pathlib import Path
import hashlib
import json
import msvcrt
import os
import re
import secrets
import tempfile
import urllib.request as http
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
import zipfile

import adapters
import arcgis
import pulllog
from version import PRIMARY, View, digest, encode, now, physical_stage, public_file, public_root


def short(error):
    msg = ' '.join(str(error).split()) or type(error).__name__
    return re.sub(r'[A-Za-z]:[\\/]\S+', 'local file', msg)[:320]


def registry(root=PRIMARY):
    public_root(root)
    entries = json.loads(public_file('mapfresh/sources.json').read_text('utf8'))
    if len(entries) != len({s['id'] for s in entries}):
        raise ValueError('Duplicate registry key')
    view = View(root)
    public = [{k: item[k] for k in ("id", "kind", "label", "layers", "period", "reason", "retrieved", "vintage")}
              for item in entries]
    if public != view.meta['sources']:
        raise ValueError('Source registry belongs to another edition')
    return entries


@contextmanager
def run_lock(spool):
    path = physical_stage(spool) / 'refresh.lock'
    with path.open('a+b') as f:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def download(s, stage, pin, mode='full'):
    url = s['url']
    if urlsplit(url).scheme not in ('https', 'ftp', 'http'):
        raise ValueError('Unsupported source protocol')
    heads = {'User-Agent': 'Mozilla/5.0 (compatible; Lea-Eddy Map/1.0)',
             'Cache-Control': 'no-cache', 'Accept-Encoding': 'identity'}
    # A validator belongs to a specific installed byte digest and URL. Never
    # bootstrap a validator from a HEAD request or a matching date alone.
    has_validator = (pin.get('url') == url and pin.get('sha256') and pin.get('etag')
                     and not s.get('onrrFile') and not pin['etag'].startswith('W/'))
    if mode == 'incremental' and not has_validator:
        # No byte cursor. Do not pull the archive on an ordinary open.
        return dict(url=url, checked=now(), incremental=True, coverage='limited', transferBytes=0,
                    scope='no validator',
                    coverageLimit='This file source has no stored strong validator and no count/IDs query. Incremental open did not download it and does not mark it fresh.',
                    reason='No stored strong validator and no count/IDs query. Incremental open did not download this archive and does not mark it fresh.')
    if has_validator:
        heads['If-None-Match'] = pin['etag']
    try:
        response = http.urlopen(http.Request(url, headers=heads), timeout=45)
    except HTTPError as e:
        if e.code == 304 and 'If-None-Match' in heads and e.geturl() == pin.get('finalUrl'):
            return dict(pin, checked=now(), validated=True)
        raise
    with response as r:
        if url.startswith('https:') and not r.geturl().startswith('https:'):
            raise ValueError('Insecure download redirect')
        if 'text/html' in r.headers.get('Content-Type', '').lower():
            raise arcgis.ArcUnavailable('Agency returned a web page instead of the download')
        folder = Path(tempfile.mkdtemp(dir=stage))
        path = folder / s.get('onrrFile', 'download')
        with path.open('xb') as out:
            while block := r.read(1024 * 512):
                out.write(block)
                if out.tell() > 2 * 1024**3:
                    raise ValueError('Archive exceeds the staging limit')
            out.flush()
            os.fsync(out.fileno())
        size = path.stat().st_size
        if size == 0 or size != int(r.headers.get('Content-Length', size)):
            raise ValueError('Incomplete download')
        obs = dict(path=str(path), sha256=digest(path), bytes=size, checked=now(),
                   url=url, finalUrl=r.geturl(), etag=r.headers.get('ETag'),
                   modified=r.headers.get('Last-Modified'))
    if s.get('member') or path.name.endswith('.xlsx'):
        with zipfile.ZipFile(path) as z:
            if sum(i.file_size for i in z.infolist()) > 4 * 1024**3:
                raise ValueError('Oversized archive')
            if s.get('member') and s['member'].casefold() not in {n.casefold() for n in z.namelist()}:
                raise ValueError('Missing archive member ' + s['member'])
            if z.testzip():
                raise ValueError('Failed archive CRC')
    return obs


def collect(s, stage, pin, mode='full'):
    if s['kind'] == 'manual' and s.get('url'):
        # Live lookup services have no installed bulk edition. Test reachability
        # without inferring data currency from the web page or metadata.
        url = s['url']
        if '/rest/services/' in url:
            url += '?f=json'
        req = http.Request(url, headers={'Cache-Control':'no-cache', 'User-Agent':'Mozilla/5.0 (compatible; Lea-Eddy Map/1.0)'})
        try:
            with http.urlopen(req, timeout=25) as response:
                if not response.read(128):
                    raise arcgis.ArcUnavailable('No response from the lookup service.')
        except HTTPError as e:
            if e.code not in (401, 403):
                raise
        raise NotImplementedError(s['reason'])
    if s['kind'] == 'ftp':
        import ftpcheck
        return ftpcheck.observe(s, stage, pin)
    if s['kind'] == 'arcgis':
        return arcgis.collect(s, stage, mode=mode, cursor=pulllog.cursor(s['id']),
                              installed_ids=pulllog.installed_ids(s['id']))
    if s['kind'] == 'file':
        return download(s, stage, pin, mode)
    raise NotImplementedError(s.get('reason') or 'No verifiable publication signal')


def evidence(obs):
    return {k: obs[k] for k in ('url', 'finalUrl', 'sha256', 'idsSha256', 'count', 'bytes',
                                 'etag', 'modified', 'fullReads', 'oidField', 'memberSha256', 'rowCount') if obs.get(k) is not None}


def index_account(source_id, obs, pin, run):
    """Keep the source index and compare it with the keys the map holds.

    A matching pinned census is itself the installed index. Without either the
    stored keys or that match, the key difference is not estimated.
    """
    path = obs.get('indexPath') or obs.get('idPath')
    ids = json.loads(Path(path).read_text(encoding='utf-8'))
    digest = pulllog.index_hash(ids)
    expected = obs.get('indexSha256') or obs.get('idsSha256')
    if digest != expected:
        raise ValueError('Source index hash does not match the query')
    kept = pulllog.retain_index(source_id, obs.get('checked') or obs.get('requested'), run, ids)
    installed = pulllog.installed_ids(source_id)
    pin_hash = (pin or {}).get('idsSha256')
    if installed is None and pin_hash and pin_hash == digest:
        pulllog.remember_installed(source_id, ids)
        installed = ids
    counts = {'sourceCount': len(ids), 'indexHash': digest, 'indexFile': kept['file']}
    if installed is None:
        counts['difference'] = 'not estimated'
        counts['differenceLimit'] = (
            'Installed source-key index is not stored and this index does not match a pinned '
            'census, so the key difference was not estimated.')
        if pin and pin.get('count') is not None:
            counts['pinnedSourceCount'] = pin['count']
        return counts
    counts.update(pulllog.key_difference(ids, installed))
    return counts


def staging_area():
    # Keep the physical C: check even for checkouts on other volumes.
    # Each checkout has its own lock and pending public downloads.
    return pulllog.spool()


def _watch(observe, source, stage, pin, mode):
    if observe is collect:
        return collect(source, stage, pin, mode)
    return observe(source, stage, pin)


def _remember(sources, accepted, observations, mode):
    """Cursors live beside the pull log. They are not part of the map edition."""
    for source in sources:
        if source['id'] not in accepted:
            continue
        obs = observations.get(source['id']) or {}
        if mode == 'full' and obs.get('sha256'):
            pulllog.store_cursor(source['id'], {
                'dataLastEditDate': obs.get('dataLastEditDate'),
                'editDateField': obs.get('editDateField'),
                'maxEdited': obs.get('maxEdited'),
                'sha256': obs.get('sha256'),
                'count': obs.get('count'),
                'retrieved': obs.get('checked'),
            })
        elif obs.get('maxEdited') is not None:
            prior = dict(pulllog.cursor(source['id']))
            prior['maxEdited'] = max(prior.get('maxEdited') or 0, obs['maxEdited'])
            prior['retrieved'] = obs.get('checked')
            pulllog.store_cursor(source['id'], prior)


def _archive(state, sources, rows, observations, stage, mode):
    """One log line per source. Payloads stay on C: and out of the public tree."""
    try:
        for source in sources:
            obs = observations.get(source['id']) or {}
            row = rows.get(source['id']) or {}
            payload = None
            incomplete = None
            error = None
            status = row.get('status') or 'FAILED'
            try:
                if obs.get('path') and obs.get('sha256'):
                    payload = pulllog.share_payload(obs['path'], obs['sha256'], '.jsonl')
                elif obs.get('metaPath') and obs.get('metaSha256'):
                    payload = pulllog.share_payload(obs['metaPath'], obs['metaSha256'], '.json')
                if status in ('STALE', 'UNAVAILABLE', 'FAILED') and not payload:
                    incomplete = pulllog.park_incomplete(stage, source['id'], state['run'])
            except Exception as exc:
                error = short(exc)
            vintage = obs.get('modified')
            if vintage is None and obs.get('dataLastEditDate') is not None:
                vintage = str(obs['dataLastEditDate'])
            elif vintage is None and obs.get('maxEdited') is not None:
                vintage = str(obs['maxEdited'])
            pulllog.append_event({
                'source': source['id'],
                'retrieved': obs.get('requested') or row.get('checked') or state.get('started'),
                'vintage': vintage,
                'checksum': obs.get('sha256') or obs.get('idsSha256') or obs.get('metaSha256'),
                'status': status,
                'counts': row.get('counts') or {},
                'mode': mode,
                'scope': row.get('scope') or obs.get('scope'),
                'coverage': row.get('coverage') or obs.get('coverage'),
                'coverageLimit': row.get('coverageLimit') or obs.get('coverageLimit'),
                'bytes': obs.get('transferBytes') if obs.get('transferBytes') is not None else obs.get('bytes'),
                'run': state.get('run'),
                'url': source.get('url'),
                'payload': payload,
                'incomplete': incomplete,
                'reason': row.get('reason'),
                'checked': row.get('checked'),
                'flag': row.get('flag'),
                'verifiedVintage': row.get('verifiedVintage'),
                'verifiedRetrieved': row.get('verifiedRetrieved'),
                'indexFile': row.get('indexFile'),
                'base': state.get('base'),
                'active': state.get('active'),
                'archiveError': error,
            })
            row.pop('indexFile', None)
    except Exception as exc:
        state['logError'] = short(exc)


def cycle(root=PRIMARY, observe=collect, progress=None, apply=True, entries=None, mode='incremental'):
    """One transaction for the entire set. Reject the entire update on any missing or unverified required input."""
    root = public_root(root)
    spool = staging_area()
    with run_lock(spool), tempfile.TemporaryDirectory(prefix='stage-', dir=spool) as tmp:
        stage = physical_stage(Path(tmp))
        view = View(root)
        sources = entries if entries is not None else registry(root)
        pins = dict(view.meta['pins'])
        if mode not in ('incremental', 'full'):
            raise ValueError('Unknown refresh mode')
        state = dict(schema=1, started=now(), base=view.meta['id'], active=view.meta['id'],
                     complete=False, rows={}, run=secrets.token_hex(10), mode=mode)
        rows, outputs, accepted, observations = state['rows'], {}, set(), {}
        def publish():
            if progress:
                progress(json.loads(encode(state)))
        def record(s, status, reason, obs=None, counts=None):
            info = obs or {}
            shown = dict(counts or {})
            index_file = shown.pop('indexFile', None)
            rows[s['id']] = dict(status=status, reason=reason, checked=info.get('checked') or now(),
                                 signal=evidence(info), counts=shown, mode=info.get('mode') or mode,
                                 scope=info.get('scope'), coverage=info.get('coverage'),
                                 coverageLimit=info.get('coverageLimit'),
                                 transferBytes=info.get('transferBytes'), requested=info.get('requested'))
            if index_file:
                rows[s['id']]['indexFile'] = index_file
        def stamp_flag(s):
            prior = pins.get(s['id']) or {}
            rows[s['id']]['flag'] = 'not-updated'
            rows[s['id']]['verifiedVintage'] = prior.get('vintage') or s.get('vintage') or 'Vintage not recorded'
            rows[s['id']]['verifiedRetrieved'] = prior.get('retrieved') or s.get('retrieved')
        def pin(s, obs, result):
            # An unchanged projection does not touch the installed pin, edition or timestamps.
            # A count-and-index result is never fresh and never rewrites the vintage.
            coverage = result.get('coverage') or obs.get('coverage')
            if result.get('flag') == 'not-updated' or (not result['changed'] and not result.get('updated')
                                                       and coverage == 'limited'):
                record(s, 'FLAGGED', result['reason'], obs, result.get('counts') or {})
                stamp_flag(s)
                if coverage:
                    rows[s['id']]['coverage'] = coverage
                return
            if not result['changed']:
                status = 'CHECKED' if coverage == 'limited' else 'FRESH'
                accepted.add(s['id'])
                record(s, status, result['reason'], obs, result.get('counts') or {})
                if coverage:
                    rows[s['id']]['coverage'] = coverage
                prior = pins.get(s['id']) or {}
                rows[s['id']]['verifiedVintage'] = prior.get('vintage') or s.get('vintage') or 'Vintage not recorded'
                rows[s['id']]['verifiedRetrieved'] = prior.get('retrieved') or s.get('retrieved')
                return
            entry = dict(evidence(obs), url=s['url'], counts=result.get('counts', {}))
            entry['retrieved'] = obs.get('checked') or now()
            if result.get('keepVintage'):
                prior = pins.get(s['id']) or {}
                entry['vintage'] = prior.get('vintage') or ('Verified revision ' + entry['sha256'][:12])
                if prior.get('retrieved'):
                    entry['retrieved'] = prior['retrieved']
            else:
                entry['vintage'] = 'Verified revision ' + entry['sha256'][:12]
            pins[s['id']] = entry
            accepted.add(s['id'])
            record(s, 'PENDING', result['reason'], obs, entry['counts'])
        rebuilt = {'dependencies': {}, 'index': None}

        def accept(group, answer):
            # The adapter has already inserted, backfilled, versioned or retained
            # every key. An unchanged projection is fresh even when unused source
            # attributes differ. A changed projection carries its rebuilt files.
            changed_files = answer['files']
            if answer['changed'] and not changed_files:
                raise ValueError('No replacement was staged')
            if set(outputs).intersection(changed_files):
                raise ValueError('Layer output conflict')
            for file in changed_files.values():
                p = Path(file)
                if not p.resolve(strict=True).is_relative_to(stage) or p.resolve() != p:
                    raise ValueError('Verification produced a redirected path')
            outputs.update(changed_files)
            for rel, path in (answer.get('dependencies') or {}).items():
                if rel in rebuilt['dependencies']:
                    raise ValueError('Dependency output conflict')
                rebuilt['dependencies'][rel] = path
            if answer.get('index'):
                if rebuilt['index']:
                    raise ValueError('Index rebuild conflict')
                rebuilt['index'] = answer['index']
            for item in group:
                pin(item, observations[item['id']], answer)
                if answer.get('stats'):
                    rows[item['id']]['stats'] = answer['stats']
        def reconcile(s, obs):
            old = pins.get(s['id'], {})
            expected = old.get('sha256') or s.get('sha256')
            if obs.get('countIndex') and (obs.get('indexPath') or obs.get('idPath')) and not obs.get('indexCounts'):
                obs = dict(obs)
                obs['indexCounts'] = index_account(s['id'], obs, old, state['run'])
            if obs.get('incremental') and not obs.get('path'):
                updated = bool(obs.get('updated') or obs.get('markFresh'))
                flag = obs.get('flag')
                if not updated and flag != 'not-updated':
                    flag = 'not-updated'
                return dict(changed=False, files={}, counts=obs.get('indexCounts') or {},
                            coverage=obs.get('coverage') or 'limited',
                            reason=obs.get('reason') or obs.get('coverageLimit')
                            or 'Incremental check transferred no records.',
                            flag=flag, updated=updated)
            if s['kind'] == 'ftp':
                return dict(changed=False, files={}, counts={}, reason=obs['reason'])
            if s.get('member') and not obs.get('validated'):
                import gotech
                obs['pin'] = old
                return gotech.reconcile(s, obs, view, stage)
            if s['kind'] == 'file' and expected and expected.lower() == obs['sha256']:
                return dict(changed=False, files={}, counts=old.get('counts', {}),
                            reason='Strong ETag confirmed the pinned archive.' if obs.get('validated')
                            else 'SHA-256 matches the installed source archive.')
            result = adapters.reconcile(s, obs, view, stage)
            if obs.get('indexCounts') or obs.get('keepVintage'):
                result = dict(result)
                if obs.get('indexCounts'):
                    result['counts'] = {**(result.get('counts') or {}), **obs['indexCounts']}
                if obs.get('keepVintage'):
                    result['keepVintage'] = True
                    result['reason'] = ((result.get('reason') or '') + ' ' + (obs.get('reason') or '')).strip()
            return result

        publish()
        try:
            view.check()
        except Exception as e:
            for s in sources:
                record(s, 'STALE', short(e))
            state.update(complete=True, completed=now())
            publish()
            _archive(state, sources, rows, observations, stage, mode)
            return state
        group = [s for s in sources if s.get('onrrFile')]
        for s in sources:
            if s['kind'] == 'manual' and not s.get('url'):
                record(s, 'FLAGGED', s.get('reason') or 'No public revision can be checked. No count/IDs query. Not marked fresh.')
                stamp_flag(s)
        publish()
        # Bounded independent pools keep the 114 production archives from
        # delaying the spatial census or the ONRR join.
        with (futures.ThreadPoolExecutor(max_workers=3) as spatial,
              futures.ThreadPoolExecutor(max_workers=4) as files):
            jobs = {}
            for s in sorted(sources, key=lambda x: not bool(x.get('onrrFile'))):
                if s['kind'] == 'manual' and not s.get('url'):
                    continue
                pool = spatial if s['kind'] == 'arcgis' else files
                jobs[pool.submit(_watch, observe, s, stage, pins.get(s['id'], {}), mode)] = s
            for task in futures.as_completed(jobs):
                s = jobs[task]
                obs = None
                try:
                    obs = task.result()
                    observations[s['id']] = obs
                    if not s.get('onrrFile'):
                        accept([s], reconcile(s, obs))
                except (arcgis.ArcUnavailable, URLError, TimeoutError, ConnectionError) as e:
                    record(s, 'UNAVAILABLE', 'source unavailable: ' + short(e), obs)
                    stamp_flag(s)
                except NotImplementedError as e:
                    record(s, 'FLAGGED', short(e), obs)
                    stamp_flag(s)
                except Exception as e:
                    record(s, 'FLAGGED', 'pull failed: ' + short(e), obs)
                    stamp_flag(s)
                publish()
        if group:
            skipped = mode == 'incremental' and any(
                not (observations.get(s['id']) or {}).get('path') for s in group)
            if skipped:
                for s in group:
                    if s['id'] not in rows:
                        info = observations.get(s['id']) or {}
                        record(s, 'FLAGGED', info.get('coverageLimit') or info.get('reason')
                               or 'No stored strong validator and no count/IDs query. Incremental open did not download this archive and does not mark it fresh.', info)
                        stamp_flag(s)
            else:
                try:
                    if len(group) != 3 or any(s['id'] not in observations for s in group):
                        raise ValueError('Incomplete ONRR source set. Association joins withheld.')
                    obs = {'inputs': {s['onrrFile']: observations[s['id']]['path'] for s in group}}
                    accept(group, adapters.reconcile({'id': 'onrr'}, obs, view, stage))
                except Exception as e:
                    for s in group:
                        if s['id'] not in rows:
                            record(s, 'FLAGGED',
                                   short(e) if isinstance(e, NotImplementedError) else 'pull failed: ' + short(e),
                                   observations.get(s['id']))
                            stamp_flag(s)
        try:
            # These historical OCD references lack a comparable source revision.
            # Preserve their installed joins byte-for-byte (or, for facilities,
            # permit only a validated newer ArcGIS edit date). They never certify
            # freshness. An outage or detected revision still blocks the switch.
            historical = {'ftp_facility', 'ftp_dictionary', 'ftp_acreage', 'ftp_spacingunit'}
            retained = {s['id'] for s in sources if s['id'] in historical and s['kind'] == 'ftp'
                        and not s.get('stamp') and not s.get('sourceSha256')
                        and rows.get(s['id'], {}).get('status') in ('UNVERIFIABLE', 'FLAGGED')}
            required = {s['id'] for s in sources if s['kind'] != 'manual'} - retained
            installing = bool(outputs or rebuilt['dependencies'] or rebuilt['index'] or pins != view.meta['pins'])
            if mode == 'full' and (set(rows) != {s['id'] for s in sources} or not required.issubset(accepted)):
                raise ValueError('Incomplete verification. Retained the entire previous edition.')
            if installing and not apply:
                raise ValueError('Observation-only pass. No changes installed.')
            if apply and installing:
                state['active'] = view.commit(outputs, pins, stage, rebuilt['dependencies'], rebuilt['index'])
                for row in rows.values():
                    if row['status'] == 'PENDING':
                        row['status'] = 'UPDATED'
        except Exception as e:
            for key in accepted:
                if rows[key]['status'] == 'PENDING':
                    rows[key].update(status='STALE', reason='Commit refused. ' + short(e))
            state['commitError'] = short(e)
        if not state.get('commitError'):
            try:
                _remember(sources, accepted, observations, mode)
            except Exception as e:
                state['cursorError'] = short(e)
        state.update(complete=True, completed=now())
        publish()
        _archive(state, sources, rows, observations, stage, mode)
        return state
