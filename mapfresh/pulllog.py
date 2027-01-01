"""Append-only pull archive on physical C:.

Payload bytes are private and never belong in the public map. Identical
checksums share one file. The log is only appended to. Incomplete transfers
stay in their own folder, apart from the validated map.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets

from arcgis import physical_stage
from version import PRIMARY, digest


def spool():
    key = hashlib.sha256(os.fsencode(os.path.normcase(str(PRIMARY)))).hexdigest()
    return physical_stage(Path(os.environ['LOCALAPPDATA']) / 'LeaEddyPublic' / key)


def pulls():
    return physical_stage(spool() / 'pulls')


def _checksum(name):
    if not re.fullmatch(r'[a-f0-9]{64}', name):
        raise ValueError('Pull archive checksum is not a sha256')
    return name


def append_event(event):
    """Append one pull event. This file is never rewritten or truncated."""
    required = ('source', 'retrieved', 'vintage', 'checksum', 'status', 'counts')
    missing = [key for key in required if key not in event]
    if missing:
        raise ValueError('Pull event is missing ' + ', '.join(missing))
    line = (json.dumps(event, sort_keys=True, separators=(',', ':'), ensure_ascii=False) + '\n').encode('utf-8')
    path = pulls() / 'log.jsonl'
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_APPEND)
    try:
        os.write(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)
    return str(path)


def share_payload(src, checksum, suffix):
    """Store payload bytes once. A second pull of the same bytes keeps the file."""
    src = Path(src)
    checksum = _checksum(checksum)
    folder = physical_stage(pulls() / 'payloads')
    dest = folder / (checksum + suffix)
    if dest.exists():
        if digest(dest) != checksum:
            raise ValueError('Stored payload does not match its checksum')
        return dest.name
    tmp = folder / (checksum + '.' + secrets.token_hex(4) + '.partial')
    with src.open('rb') as incoming, tmp.open('xb') as out:
        while block := incoming.read(1024 * 1024):
            out.write(block)
        out.flush()
        os.fsync(out.fileno())
    if digest(tmp) != checksum:
        tmp.unlink(missing_ok=True)
        raise ValueError('Payload changed before it was archived')
    try:
        os.replace(tmp, dest)
    except FileExistsError:
        tmp.unlink(missing_ok=True)
    if digest(dest) != checksum:
        raise ValueError('Archived payload failed readback')
    return dest.name


def park_incomplete(stage, source, run):
    """Keep a failed transfer. Never promote it into the validated map."""
    stage = physical_stage(stage)
    found = [path for path in stage.rglob('*')
             if path.is_file() and path.suffix in ('.jsonl', '.json', '.zip')
             and path.parent.name.startswith(source + '-')]
    if not found:
        return None
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,80}', source) or not re.fullmatch(r'[a-f0-9]{20}', run):
        raise ValueError('Unsafe incomplete-pull name')
    folder = physical_stage(pulls() / 'incomplete' / run / source)
    saved = []
    for path in found:
        dest = folder / (secrets.token_hex(4) + '-' + path.name)
        if dest.exists():
            continue
        with path.open('rb') as incoming, dest.open('xb') as out:
            while block := incoming.read(1024 * 1024):
                out.write(block)
            out.flush()
            os.fsync(out.fileno())
        saved.append(str(dest))
    return saved or None


def load_cursors():
    path = pulls() / 'cursors.json'
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('Pull cursor file is not a map')
    return data


def cursor(source):
    value = load_cursors().get(source) or {}
    if not isinstance(value, dict):
        raise ValueError('Pull cursor is not a record')
    return value


def store_cursor(source, value):
    """Current cursors only. Each value is also copied onto that pull's log event."""
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,80}', source):
        raise ValueError('Unsafe cursor name')
    current = load_cursors()
    current[source] = value
    path = pulls() / 'cursors.json'
    tmp = path.with_name('cursors-' + secrets.token_hex(4) + '.tmp')
    raw = (json.dumps(current, sort_keys=True, separators=(',', ':')) + '\n').encode('ascii')
    with tmp.open('xb') as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)


def _source_name(source):
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,80}', source):
        raise ValueError('Unsafe source name')
    return source


def index_bytes(ids):
    """Canonical source-key index. The same bytes are the index hash input."""
    if not isinstance(ids, list) or any(type(item) is not int for item in ids):
        raise ValueError('Source index is not a list of integer keys')
    if ids != sorted(set(ids)):
        raise ValueError('Source index is not a sorted set of keys')
    return (json.dumps(ids, separators=(',', ':')) + '\n').encode('ascii')


def index_hash(ids):
    return hashlib.sha256(index_bytes(ids)).hexdigest()


def retain_index(source, retrieved, run, ids):
    """Keep this run's count and key index. History is append-only and is never purged.

    Identical index bytes share one file, the same way identical payloads do.
    A later run appends its own history line and does not rewrite an older one.
    """
    source = _source_name(source)
    if not re.fullmatch(r'[a-f0-9]{20}', run):
        raise ValueError('Unsafe index run id')
    if not isinstance(retrieved, str) or not retrieved or len(retrieved) > 40 or '\n' in retrieved:
        raise ValueError('Unsafe index time')
    raw = index_bytes(ids)
    digest = hashlib.sha256(raw).hexdigest()
    folder = physical_stage(pulls() / 'indexes' / source)
    dest = folder / (digest + '.json')
    if dest.exists():
        if hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
            raise ValueError('Stored index does not match its checksum')
    else:
        tmp = folder / (digest + '.' + secrets.token_hex(4) + '.partial')
        with tmp.open('xb') as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        if hashlib.sha256(tmp.read_bytes()).hexdigest() != digest:
            tmp.unlink(missing_ok=True)
            raise ValueError('Index changed before it was stored')
        try:
            os.replace(tmp, dest)
        except FileExistsError:
            tmp.unlink(missing_ok=True)
        if hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
            raise ValueError('Stored index failed readback')
    event = {'source': source, 'retrieved': retrieved, 'run': run, 'count': len(ids),
             'sha256': digest, 'file': source + '/' + digest + '.json'}
    line = (json.dumps(event, sort_keys=True, separators=(',', ':')) + '\n').encode('ascii')
    path = physical_stage(pulls() / 'indexes') / 'history.jsonl'
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_APPEND)
    try:
        os.write(fd, line)
        os.fsync(fd)
    finally:
        os.close(fd)
    return {'count': len(ids), 'sha256': digest, 'file': event['file']}


def installed_ids(source):
    """Source keys the map holds, or None when that index has not been stored."""
    source = _source_name(source)
    path = pulls() / 'installed' / (source + '.json')
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding='ascii'))
    ids = data.get('ids')
    if index_hash(ids) != data.get('sha256'):
        raise ValueError('Installed index does not match its checksum')
    return ids


def remember_installed(source, ids):
    """Record keys the map holds. Older snapshots stay. This does not delete an index."""
    source = _source_name(source)
    digest = index_hash(ids)
    folder = physical_stage(pulls() / 'installed')
    body = (json.dumps({'count': len(ids), 'ids': ids, 'sha256': digest},
                       separators=(',', ':')) + '\n').encode('ascii')
    snap = folder / (source + '-' + digest + '.json')
    if not snap.exists():
        tmp = folder / (source + '-' + digest + '.' + secrets.token_hex(4) + '.partial')
        with tmp.open('xb') as out:
            out.write(body)
            out.flush()
            os.fsync(out.fileno())
        try:
            os.replace(tmp, snap)
        except FileExistsError:
            tmp.unlink(missing_ok=True)
    pointer = folder / (source + '.json')
    tmp = folder / (source + '.' + secrets.token_hex(4) + '.tmp')
    with tmp.open('xb') as out:
        out.write(body)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, pointer)
    return digest


def key_difference(source_ids, installed):
    """Keys the source has that the map does not, and installed keys the source no longer lists."""
    source_set = set(source_ids)
    installed_set = set(installed)
    return {'sourceCount': len(source_ids), 'installedCount': len(installed),
            'notInstalled': len(source_set - installed_set),
            'notInSource': len(installed_set - source_set)}
