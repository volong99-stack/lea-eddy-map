"""Versioned layers for the file map and the static website.

One atomic change to index.html commits the complete graph, including eager
script URLs and the lazy loader's route table. Never rewrite an open version.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import stat
import time

from arcgis import physical_stage

HOME = Path(__file__).absolute().parent
PRIMARY = HOME.parent
TAG = '<script type="application/json" id="lea-version">'
END = '</script>'
EAGER = ('OSE-Overlay-QA/integrated-ose.js', 'data/facilities.js', 'data/status-counts.js')
ALLOWED = {*EAGER, 'OSE-Overlay-QA/coverage.json', 'data/wells-points.js', 'data/onrr-holding.js',
           'surface-ownership/blm-sma-lea-eddy.js',
           'state-leases/slo-oil-gas-leases-lea-eddy.js', 'OSE-Overlay-QA/ose-layer.js'}
# Files the additive pass may rewrite in place, in the same commit as the
# routed layers they are derived from. The digest below is this edition's
# dependency manifest. A later commit records the new digest in the page.
REBUILDABLE = {'sublayers/inventory.js'}
DEP_PIN = '4c36a0dd97c21f57a44d56ee8dc1fc0e65faeb89da3cf1cf209a4ee9633290d1'


def apply_index_edits(body, edits):
    """Replace the spud window labels that the well roster just rebuilt."""
    if not edits:
        return body
    asof = edits['asof']
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', asof):
        raise ValueError('Spud as-of date is not a calendar day')

    def option(body, value, label, count):
        pattern = rf'(<option value="{value}">{label} — )[0-9,]+( wells</option>)'
        body, found = re.subn(pattern, lambda match: match.group(1) + f'{count:,}' + match.group(2), body, count=1)
        if found != 1:
            raise ValueError('Spud window label missing: ' + label)
        return body

    body = option(body, '90', 'Last 90 days', edits['n90'])
    body = option(body, '365', 'Last 12 months', edits['n365'])
    body, found = re.subn(r'const SPUD_ASOF = "\d{4}-\d{2}-\d{2}"',
                          f'const SPUD_ASOF = "{asof}"', body, count=1)
    if found != 1 or body.count('const SPUD_ASOF') != 1:
        raise ValueError('Spud as-of date missing')
    return body


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False).replace('<', '\\u003c')


def atomic(path, data):
    path = Path(path)
    tmp = path.with_name('.' + path.name + '-' + secrets.token_hex(8) + '.tmp')
    try:
        with tmp.open('xb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        for i in range(6):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if i == 5:
                    raise
                time.sleep(.12)
    finally:
        tmp.unlink(missing_ok=True)


def relative(s):
    p = PurePosixPath(s)
    if p.is_absolute() or '..' in p.parts or ':' in s or '\\' in s or not s:
        raise ValueError('Invalid layer path')
    return p.as_posix()


def real_dir(root):
    root = Path(root).absolute()
    if any(p.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
           for p in (*reversed(root.parents), root)) or root != root.resolve(strict=True):
        raise ValueError('Redirected map directory')
    return root


def public_root(root):
    """Reject other checkouts before looking at their files."""
    if Path(root) != PRIMARY:
        raise ValueError('Only this public checkout can be refreshed')
    real_dir(HOME)
    return PRIMARY


def public_file(rel):
    path = PRIMARY / relative(rel)
    real_dir(path.parent)
    if path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError('Redirected map file')
    return path


def manifest(body):
    if body.count(TAG) != 1:
        raise ValueError('Missing or ambiguous Lea-Eddy version')
    m = json.loads(body.split(TAG)[1].split(END)[0])
    if (m['schema'] != 1 or not re.fullmatch('[a-f0-9]{24}', m['id'])
            or set(m['hashes']) != ALLOWED or not set(m['routes']).issubset(ALLOWED)
            or len({s['id'] for s in m['sources']}) != len(m['sources'])
            or not set(m['pins']).issubset(s['id'] for s in m['sources'])):
        raise ValueError('Unknown Lea-Eddy version')
    for name, target in m['routes'].items():
        if not re.fullmatch('mapfresh/versions/[a-f0-9]{24}/' + re.escape(m['hashes'][name] + Path(name).suffix), target):
            raise ValueError('Layer route does not match its verified object')
    return m


def bind(body, old, new):
    for rel in EAGER:
        token = '<script src="' + old['routes'].get(rel, rel) + '">'
        if body.count(token) != 1:
            raise ValueError('Missing eager layer ' + rel)
        body = body.replace(token, '<script src="' + new['routes'].get(rel, rel) + '">')
    prefix, rest = body.split(TAG)
    return prefix + TAG + encode(new) + END + rest.split(END, 1)[1]


class View:
    """Resolve each input through the same pinned edition, including lazy joins."""
    def __init__(self, root):
        self.root = public_root(root)
        self.index = public_file('index.html')
        self.body = self.index.read_bytes().decode('utf-8')
        self.meta = manifest(self.body)

    def __truediv__(self, rel):
        key = relative(str(rel).replace('\\', '/'))
        return public_file(self.meta['routes'].get(key, key))

    def check(self):
        bind(self.body, self.meta, self.meta)  # also check all eager script bindings
        for rel, check in self.meta['hashes'].items():
            path = self / rel
            if path != path.resolve(strict=True) or digest(path) != check:
                raise ValueError('Installed layer changed outside its manifest: ' + rel)

    def commit(self, outputs, pins, stage, dependencies=None, index_edits=None):
        """Install routed layers and the dependencies rebuilt in this same pass.

        A failure removes the new version directory and restores any dependency
        file this attempt replaced. The page is replaced last, so a failed
        attempt leaves the published build byte-identical.
        """
        physical_stage(stage)
        self.check()
        dependencies = dict(dependencies or {})
        outputs = dict(outputs)
        for rel in list(outputs):
            if rel in REBUILDABLE:
                dependencies.setdefault(rel, outputs.pop(rel))
        if not outputs and pins == self.meta['pins'] and not dependencies and not index_edits:
            return self.meta['id']
        inventory = public_file('mapfresh/dependencies.json')
        recorded = self.meta.get('dependencies', DEP_PIN)
        if digest(inventory) != recorded:
            raise ValueError('Dependency manifest belongs to another build')
        dep_map = json.loads(inventory.read_bytes())
        for rel, expected in dep_map.items():
            if rel not in dependencies and digest(public_file(rel)) != expected:
                raise ValueError('Dependent layer changed outside this edition: ' + rel)
        for rel in dependencies:
            if rel not in REBUILDABLE or rel not in dep_map:
                raise ValueError('No same-pass rebuild for ' + rel)
        meta = json.loads(encode(self.meta))
        edition = secrets.token_hex(12)
        dest = None
        manifest_backup = inventory.read_bytes()
        file_backups = {}
        wrote_page = False
        try:
            if outputs:
                dest = real_dir(self.root / 'mapfresh') / 'versions'
                dest.mkdir(exist_ok=True)
                real_dir(dest)
                dest = dest / edition
                dest.mkdir()
                for rel, file in outputs.items():
                    if rel not in ALLOWED:
                        raise ValueError('No pinned map loader for ' + rel)
                    file = Path(file)
                    if not file.resolve(strict=True).is_relative_to(stage) or file.resolve() != file:
                        raise ValueError('Untrusted staged file')
                    key = digest(file)
                    if key == self.meta['hashes'].get(rel):
                        continue
                    # These are FINAL immutable objects. No unverified staging on mirrors.
                    item = dest / (key + Path(rel).suffix)
                    data = file.read_bytes()
                    with item.open('xb') as fp:
                        fp.write(data)
                        fp.flush()
                        os.fsync(fp.fileno())
                    if digest(item) != key:
                        raise ValueError('Final object readback failed')
                    meta['routes'][rel] = item.relative_to(self.root).as_posix()
                    meta['hashes'][rel] = key
            rendered = manifest_backup
            for rel, file in dependencies.items():
                file = Path(file)
                if not file.resolve(strict=True).is_relative_to(stage) or file.resolve() != file:
                    raise ValueError('Untrusted staged dependency')
                target = public_file(rel)
                file_backups[rel] = target.read_bytes()
                data = file.read_bytes()
                atomic(target, data)
                if digest(target) != digest(file):
                    raise ValueError('Dependency readback failed')
                previous = dep_map[rel]
                dep_map[rel] = digest(target)
                needle = ('"' + rel + '": "' + previous + '"').encode('ascii')
                replacement = ('"' + rel + '": "' + dep_map[rel] + '"').encode('ascii')
                if rendered.count(needle) != 1:
                    raise ValueError('Dependency hash is not unique: ' + rel)
                rendered = rendered.replace(needle, replacement, 1)
            if dependencies:
                atomic(inventory, rendered)
                if digest(inventory) != hashlib.sha256(rendered).hexdigest():
                    raise ValueError('Dependency manifest readback failed')
                if json.loads(inventory.read_bytes())[next(iter(dependencies))] != dep_map[next(iter(dependencies))]:
                    raise ValueError('Dependency manifest does not record the rebuilt file')
            meta['dependencies'] = digest(inventory)
            meta.update(pins=pins, id=edition)
            content = apply_index_edits(bind(self.body, self.meta, meta), index_edits)
            if manifest(content) != meta:
                raise ValueError('Version manifest readback failed')
            self.check()
            if self.index.read_bytes() != self.body.encode('utf-8'):
                raise ValueError('Concurrent map change, retry required')
            atomic(self.index, content.encode('utf-8'))
            wrote_page = True
            return edition
        except Exception:
            if not wrote_page:
                for rel, data in file_backups.items():
                    atomic(public_file(rel), data)
                if inventory.read_bytes() != manifest_backup:
                    atomic(inventory, manifest_backup)
                if dest is not None and dest.exists():
                    parent = dest.parent
                    shutil.rmtree(dest, ignore_errors=True)
                    if parent.name == 'versions' and parent.exists() and not any(parent.iterdir()):
                        parent.rmdir()
            raise
