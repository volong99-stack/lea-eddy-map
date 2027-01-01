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
