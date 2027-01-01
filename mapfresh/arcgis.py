"""Authoritative ArcGIS observations for the Lea/Eddy native refresh runner.

Each observation contains a sorted OBJECTID census and *all* returned attributes
and geometry in that exact order. A second full read must agree. No metadata
timestamp, row count, cached observation or partial page can certify freshness.
The caller reconciles these observations to installed, verified layer pins.
"""
from __future__ import annotations

import ctypes
import datetime as dt
import gzip
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib import error, parse, request


class ArcUnavailable(RuntimeError):
    """No authoritative response could be retrieved."""


class ArcInvalid(RuntimeError):
    """A response is incomplete, inconsistent, or otherwise unsafe to use."""


class _Meter:
    def __init__(self):
        self.n = 0
        self._lock = threading.Lock()

    def add(self, count):
        with self._lock:
            self.n += count


def physical_stage(stage):
    """Check each path component before creating it; reject SUBST and junctions."""
    root = Path(stage)
    if (os.name != "nt" or not root.is_absolute() or root.drive.upper() != "C:"
            or ".." in root.parts or any(":" in s for s in root.parts[1:])):
        raise ArcInvalid("ArcGIS staging requires an absolute physical C: path")
    device = ctypes.create_unicode_buffer(1024)
    kernel = ctypes.windll.kernel32
    if (kernel.GetDriveTypeW(root.anchor) != 3
            or not kernel.QueryDosDeviceW(root.drive, device, len(device))
            or not device.value.lower().startswith("\\device\\harddiskvolume")):
        raise ArcInvalid("C: is not a fixed physical volume")
    part = Path(root.anchor)
    for name in root.parts[1:]:
        part = part / name
        part.mkdir(exist_ok=True)
        if part.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ArcInvalid("reparse point in staging path")
    if root.resolve(strict=True) != root:
        raise ArcInvalid("redirected staging path")
    return root


def _get(url, *, meter=None, **params):
    req = request.Request(url + "?" + parse.urlencode(dict(f="json", **params)),
                          headers={"User-Agent": "Mozilla/5.0 (compatible; Lea-Eddy-Map/2.0)",
                                   "Cache-Control": "no-cache, no-store",
                                   "Pragma": "no-cache", "Accept-Encoding": "gzip"})
    for attempt in range(3):
        try:
            with request.urlopen(req, timeout=55) as reply:
                if parse.urlsplit(reply.geturl()).scheme != "https":
                    raise ArcInvalid("ArcGIS redirected away from HTTPS")
                body = reply.read()
                if reply.headers.get("Content-Encoding", "").lower() == "gzip":
                    body = gzip.decompress(body)
            if meter is not None:
                meter.add(len(body))
            break
        except (OSError, http.client.HTTPException, EOFError) as exc:
            if attempt == 2 or (isinstance(exc, error.HTTPError)
                                and exc.code not in (408, 429, 500, 502, 503, 504)):
                raise ArcUnavailable(f"ArcGIS request failed: {exc}") from exc
            time.sleep(1 + 2 * attempt)
    try:
        result = json.loads(body)
    except ValueError as exc:
        raise ArcInvalid("ArcGIS response is not valid JSON") from exc
    if not isinstance(result, dict):
        raise ArcInvalid("ArcGIS response must be an object")
    if "error" in result:
        msg = result["error"]
        if not isinstance(msg, dict):
            raise ArcInvalid("malformed ArcGIS error")
        raise ArcUnavailable(f"ArcGIS {msg.get('code')}: {msg.get('message')}")
    return result


def _encode(obj):
    try:
        return (json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                           allow_nan=False) + "\n").encode("utf-8")
    except (ValueError, TypeError) as exc:
        raise ArcInvalid("non-finite or malformed ArcGIS content") from exc


def _filters(source):
    if source.get("geometries"):
        # The packaged SMA source was selected with separate county envelopes.
        # Preserve that union, including features spanning both envelopes.
        return [_filters(dict(source, geometries=None, geometry=box))
                for box in source["geometries"]]
    args = {"where": source.get("where") or "1=1"}
    geometry = source.get("geometry")
    if geometry is not None:
        if isinstance(geometry, (list, tuple)):
            geometry = ",".join(map(str, geometry))
        elif isinstance(geometry, dict):
            geometry = json.dumps(geometry, separators=(",", ":"))
        args.update(geometry=geometry, geometryType=source.get("geometryType", "esriGeometryEnvelope"),
                    spatialRel=source.get("spatialRel", "esriSpatialRelIntersects"),
                    inSR=source.get("inSR", 4326))
    return args


def _census(query, filters, oid, meter=None):
    if isinstance(filters, list):
        return sorted({i for one in filters for i in _census(query, one, oid, meter)})
    # ArcGIS returnIdsOnly has no feature transfer cap. Independently check
    # returnCountOnly, then use the actual IDs (including gaps) to build pages.
    reply = _get(query, meter=meter, **filters, returnIdsOnly="true")
    ids = reply.get("objectIds")
    if (not isinstance(ids, list) or not ids or reply.get("exceededTransferLimit")
            or any(type(i) is not int for i in ids) or len(set(ids)) != len(ids)):
        raise ArcInvalid("empty, truncated, duplicate or non-integer ArcGIS ID census")
    if str(reply.get("objectIdFieldName", oid)).casefold() != oid.casefold():
        raise ArcInvalid("ArcGIS ID field changed during scan")
    count = _get(query, meter=meter, **filters, returnCountOnly="true").get("count")
    if type(count) is not int or count != len(ids):
        raise ArcInvalid(f"ArcGIS ID census has {len(ids)} rows, source reports {count}")
    return sorted(ids)


def _page(query, filters, oid, ids, options, required, meter=None):
    # Range predicates avoid large objectIds URLs (some servers cap these at
    # 1,000 IDs). Comparing the exact set also catches inserts in an ID gap.
    if isinstance(filters, list):
        args = dict(where=filters[0]["where"], objectIds=",".join(map(str, ids)))
    else:
        args = dict(filters)
        args["where"] = f"({filters['where']}) AND {oid} >= {ids[0]} AND {oid} <= {ids[-1]}"
    reply = _get(query, meter=meter, **args, **options)
    rows = reply.get("features")
    if not isinstance(rows, list):
        raise ArcInvalid(f"missing ArcGIS features at {oid} {ids[0]}")
    if reply.get("exceededTransferLimit") and len(rows) < len(ids) and len(ids) > 1:
        mid = len(ids) // 2
        return (_page(query, filters, oid, ids[:mid], options, required, meter)
                + _page(query, filters, oid, ids[mid:], options, required, meter))
    if len(rows) != len(ids):
        raise ArcInvalid(f"{oid} {ids[0]}..{ids[-1]} returned {len(rows)} of {len(ids)}")
    sr = reply.get("spatialReference") or {}
    if sr.get("latestWkid", sr.get("wkid", 4326)) != 4326:
        raise ArcInvalid("unexpected coordinate system (expected WGS84)")
    ordered = {}
    for row in rows:
        attrs = row.get("attributes") if isinstance(row, dict) else None
        if not isinstance(attrs, dict) or type(attrs.get(oid)) is not int:
            raise ArcInvalid("missing ArcGIS object ID in feature")
        if not required.issubset(attrs):
            raise ArcInvalid(f"{oid} {attrs[oid]} missing fields: {sorted(required - attrs.keys())[:4]}")
        if attrs[oid] in ordered:
            raise ArcInvalid(f"duplicate {oid} {attrs[oid]} in page")
        ordered[attrs[oid]] = row
    if sorted(ordered) != ids:
        raise ArcInvalid(f"ArcGIS ID mismatch in {oid} {ids[0]}..{ids[-1]}")
    return b"".join(_encode(ordered[i]) for i in ids)


def _scan(query, filters, oid, ids, options, required, size, output=None, meter=None):
    digest = hashlib.sha256()
    # Bound the number of queued pages as well as concurrent requests. A large
    # polygon page must not cause all following pages to accumulate in memory.
    with ThreadPoolExecutor(max_workers=2) as pool:
        for base in range(0, len(ids), size * 2):
            futures = [pool.submit(_page, query, filters, oid, ids[i:i + size], options, required, meter)
                       for i in range(base, min(base + size * 2, len(ids)), size)]
            for future in futures:
                page = future.result()
                digest.update(page)
                if output is not None:
                    output.write(page)
    return digest.hexdigest()


def _now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _stamp(milliseconds):
    if type(milliseconds) is not int:
        raise ArcInvalid("Edit cursor is not an integer millisecond time")
    return dt.datetime.fromtimestamp(milliseconds / 1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _and_where(filters, clause):
    if isinstance(filters, list):
        return [_and_where(one, clause) for one in filters]
    narrowed = dict(filters)
    narrowed["where"] = f"({filters['where']}) AND ({clause})"
    return narrowed


def _max_attr(path, field):
    if not field:
        return None
    found = None
    with Path(path).open("rb") as stream:
        for line in stream:
            value = json.loads(line)["attributes"].get(field)
            if type(value) is float and value.is_integer():
                value = int(value)
            if type(value) is int and (found is None or value > found):
                found = value
    return found


def _prepare(source, meter):
    root = physical_stage(source["_stage"])
    name = source["id"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,100}", name):
        raise ArcInvalid("unsafe source id")
    url = source["url"].rstrip("/")
    if not re.fullmatch(r"https://[^?#]+/(?:FeatureServer|MapServer)/\d+", url, re.I):
        raise ArcInvalid("expected a pinned ArcGIS HTTPS layer endpoint")
    filters = _filters(source)
    metadata = _get(url, meter=meter)
    fields = metadata.get("fields") or []
    oid = (metadata.get("objectIdField") or metadata.get("objectIdFieldName")
           or next((f["name"] for f in fields if f["type"] == "esriFieldTypeOID"), ""))
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", oid):
        raise ArcInvalid("ArcGIS schema lacks a valid object ID field")
    required = {f["name"] for f in fields if f["type"] not in
                ("esriFieldTypeGeometry", "esriFieldTypeBlob", "esriFieldTypeRaster")}
    size = max(1, min(int(metadata.get("maxRecordCount") or 1000),
                      int(source.get("pageSize", 2000)), 6000))
    if isinstance(filters, list):
        size = min(size, 64)
    options = dict(outFields="*", returnGeometry="true", outSR=4326)
    for dim in ("M", "Z"):
        if metadata.get("has" + dim):
            options["return" + dim] = "true"
    if source.get("maxAllowableOffset") is not None:
        options["maxAllowableOffset"] = source["maxAllowableOffset"]
    names = {f.get("name") for f in fields}
    edit_field = (metadata.get("editFieldsInfo") or {}).get("editDateField")
    if edit_field and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", edit_field):
        raise ArcInvalid("Unsafe editor-tracking field name")
    business = "last_edited_on" if "last_edited_on" in names else None
    return dict(root=root, name=name, url=url, query=url + "/query", filters=filters, metadata=metadata,
                oid=oid, required=required, size=size, options=options, editField=edit_field, business=business,
                clock=(metadata.get("editingInfo") or {}).get("dataLastEditDate"))


def _write_meta(folder, metadata):
    path = folder / "metadata.json"
    raw = json.dumps(metadata, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    with path.open("xb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    return str(path), hashlib.sha256(raw).hexdigest()


def _partition_ids(query, filters, oid, meter):
    """ID census that may be empty. A full reconciliation still rejects an empty layer."""
    if isinstance(filters, list):
        found = []
        for one in filters:
            found.extend(_partition_ids(query, one, oid, meter))
        # The county envelopes overlap. A feature in both is one source key.
        return sorted(set(found))
    reply = _get(query, meter=meter, **filters, returnIdsOnly="true")
    ids = reply.get("objectIds") or []
    if (reply.get("exceededTransferLimit") or not isinstance(ids, list)
            or any(type(i) is not int for i in ids) or len(set(ids)) != len(ids)):
        raise ArcInvalid("truncated, duplicate or non-integer ArcGIS partition")
    if str(reply.get("objectIdFieldName", oid)).casefold() != oid.casefold():
        raise ArcInvalid("ArcGIS ID field changed during the partition")
    count = _get(query, meter=meter, **filters, returnCountOnly="true").get("count")
    if type(count) is not int or count != len(ids):
        raise ArcInvalid(f"ArcGIS partition has {len(ids)} rows, source reports {count}")
    return sorted(ids)


def _read_partition(prepared, filters, meter):
    query, oid = prepared["query"], prepared["oid"]
    ids = _partition_ids(query, filters, oid, meter)
    folder = Path(tempfile.mkdtemp(prefix=prepared["name"] + "-", dir=prepared["root"]))
    meta_path, meta_sha = _write_meta(folder, prepared["metadata"])
    if not ids:
        return dict(ids=ids, folder=folder, metaPath=meta_path, metaSha256=meta_sha, sha256=None, path=None)
    id_file, rows_file = folder / "ids.json", folder / "features.jsonl"
    encoded = _encode(ids)
    with id_file.open("xb") as out:
        out.write(encoded)
        out.flush()
        os.fsync(out.fileno())
    options, required, size = prepared["options"], prepared["required"], prepared["size"]
    scan = (query, filters, oid, ids, options, required, size)
    with rows_file.open("xb") as out:
        content = _scan(*scan, output=out, meter=meter)
        out.flush()
        os.fsync(out.fileno())
    if ids != _partition_ids(query, filters, oid, meter):
        raise ArcInvalid("ArcGIS partition changed during the first read")
    if _scan(*scan, meter=meter) != content:
        raise ArcInvalid("ArcGIS partition changed between reads")
    with rows_file.open("rb") as inp:
        if hashlib.file_digest(inp, "sha256").hexdigest() != content:
            raise ArcInvalid("staged ArcGIS partition failed readback")
    return dict(ids=ids, folder=folder, metaPath=meta_path, metaSha256=meta_sha, sha256=content,
                path=str(rows_file), idPath=str(id_file), idsSha256=hashlib.sha256(encoded).hexdigest(),
                count=len(ids))


def _full(source, stage):
    """Two complete reads. This is the reconciliation path, not the open path."""
    meter = _Meter()
    requested = _now()
    prepared = _prepare(dict(source, _stage=stage), meter)
    query, filters, oid = prepared["query"], prepared["filters"], prepared["oid"]
    ids = _census(query, filters, oid, meter)
    folder = Path(tempfile.mkdtemp(prefix=prepared["name"] + "-", dir=prepared["root"]))
    meta_path, meta_sha = _write_meta(folder, prepared["metadata"])
    id_file, rows_file = folder / "ids.json", folder / "features.jsonl"
    encoded = _encode(ids)
    with id_file.open("xb") as out:
        out.write(encoded)
        out.flush()
        os.fsync(out.fileno())
    options, required, size = prepared["options"], prepared["required"], prepared["size"]
    scan = (query, filters, oid, ids, options, required, size)
    with rows_file.open("xb") as out:
        content = _scan(*scan, output=out, meter=meter)
        out.flush()
        os.fsync(out.fileno())
    if ids != _census(query, filters, oid, meter):
        raise ArcInvalid("ArcGIS ID set changed during first full read")
    if _scan(*scan, meter=meter) != content:
        raise ArcInvalid("ArcGIS row content changed between full reads")
    if ids != _census(query, filters, oid, meter):
        raise ArcInvalid("ArcGIS ID set changed during confirmation")
    with rows_file.open("rb") as inp:
        if hashlib.file_digest(inp, "sha256").hexdigest() != content:
            raise ArcInvalid("staged ArcGIS rows failed readback")
    if id_file.read_bytes() != encoded:
        raise ArcInvalid("staged ArcGIS IDs failed readback")
    return dict(idsSha256=hashlib.sha256(encoded).hexdigest(), sha256=content,
                path=str(rows_file), idPath=str(id_file), oidField=oid,
                count=len(ids), fullReads=2, pageSize=size, mode="full", scope="full layer",
                coverage="complete", maxAllowableOffset=options.get("maxAllowableOffset"),
                requested=requested, checked=_now(), transferBytes=meter.n,
                metaPath=meta_path, metaSha256=meta_sha,
                dataLastEditDate=prepared["clock"], editDateField=prepared["editField"],
                maxEdited=_max_attr(rows_file, prepared["business"]))


def _stop(prepared, meter, requested, folder, meta, **extra):
    meta_path, meta_sha = meta
    reason = extra.pop("reason")
    return dict(extra, mode="incremental", incremental=True, scope=extra.get("scope"),
                url=prepared["url"], oidField=prepared["oid"], requested=requested, checked=_now(),
                transferBytes=meter.n, metaPath=meta_path, metaSha256=meta_sha,
                dataLastEditDate=prepared["clock"], editDateField=prepared["editField"], reason=reason)


def _has_update_signal(prepared, cursor):
    """True when this run can add or correct through a stored cursor. A count is not a signal."""
    cursor = cursor or {}
    if prepared["clock"] is not None and cursor.get("dataLastEditDate") is not None and cursor.get("sha256"):
        return True
    if prepared["editField"] and cursor.get("dataLastEditDate") is not None:
        return True
    if prepared["business"] and cursor.get("maxEdited") is not None:
        return True
    return False


def _count_and_index(prepared, meter, requested, folder, meta, reason):
    """Count and ID index only. Never downloads feature attributes or geometry."""
    try:
        ids = _partition_ids(prepared["query"], prepared["filters"], prepared["oid"], meter)
    except ArcInvalid as exc:
        limit = ("No count/IDs query. " + str(exc)
                 + " The source count and key difference were not estimated.")
        return _stop(prepared, meter, requested, folder, meta, coverage="limited", markFresh=False,
                     flag="not-updated", scope="no count/IDs query", coverageLimit=limit, reason=limit)
    encoded = _encode(ids)
    digest = hashlib.sha256(encoded).hexdigest()
    id_file = folder / "ids.json"
    with id_file.open("xb") as out:
        out.write(encoded)
        out.flush()
        os.fsync(out.fileno())
    if id_file.read_bytes() != encoded:
        raise ArcInvalid("Staged source index failed readback")
    return _stop(prepared, meter, requested, folder, meta, coverage="limited", markFresh=False,
                 flag="not-updated", countIndex=True, scope="count and index", coverageLimit=reason,
                 reason=reason, count=len(ids), idsSha256=digest, idPath=str(id_file),
                 indexPath=str(id_file), indexSha256=digest, indexCount=len(ids))


def _incremental(source, stage, cursor):
    """Transfer a reliable delta, or count and index when no delta exists.

    A metadata check is not a fresh layer. Wells_Public publishes no edit clock
    and no editor-tracking field, so an ordinary open counts and indexes it and
    does not download attributes. Facilities with a stored last_edited_on cursor
    transfer only rows edited after that cursor. That date is not proof that
    every other row is unchanged.
    """
    meter = _Meter()
    requested = _now()
    cursor = cursor or {}
    prepared = _prepare(dict(source, _stage=stage), meter)
    folder = Path(tempfile.mkdtemp(prefix=prepared["name"] + "-inc-", dir=prepared["root"]))
    meta = _write_meta(folder, prepared["metadata"])
    clock, stored_clock = prepared["clock"], cursor.get("dataLastEditDate")
    if clock is not None and stored_clock is not None and clock == stored_clock and cursor.get("sha256"):
        return _stop(prepared, meter, requested, folder, meta, coverage="complete", markFresh=True,
                     sha256=cursor["sha256"], count=cursor.get("count"), scope="service edit cursor",
                     reason="Service edit clock matches the last full reconciliation. No records transferred.")
    field = prepared["editField"]
    if field and stored_clock is not None and clock not in (None, stored_clock):
        clause = f"{field} > timestamp '{_stamp(stored_clock)}'"
        return _delta(prepared, meter, requested, _and_where(prepared["filters"], clause), field, "complete", None)
    business = prepared["business"]
    if business and cursor.get("maxEdited") is not None:
        clause = f"{business} > timestamp '{_stamp(cursor['maxEdited'])}'"
        limit = ("last_edited_on is the agency edit date on each facility, not a service "
                 "editor-tracking field. Rows whose edit date did not change were not transferred "
                 "and are not marked fresh. A full reconciliation covers those rows.")
        return _delta(prepared, meter, requested, _and_where(prepared["filters"], clause), business, "limited", limit)
    if business:
        reason = ("No stored edit cursor, so this run cannot update incrementally. "
                  "Counted and indexed by the service ID query. Not marked fresh.")
    else:
        reason = ("No change signal. This layer publishes no service edit clock and no "
                  "editor-tracking date. Counted and indexed. Not marked fresh.")
    return _count_and_index(prepared, meter, requested, folder, meta, reason)


def _delta(prepared, meter, requested, filters, field, coverage, limit):
    part = _read_partition(prepared, filters, meter)
    scope = f"{field} after the stored cursor"
    if not part["ids"]:
        reason = f"Incremental {field} partition returned no rows. {limit or 'The stored layer is current with that cursor.'}"
        return _stop(prepared, meter, requested, part["folder"], (part["metaPath"], part["metaSha256"]),
                     coverage=coverage, markFresh=coverage == "complete", coverageLimit=limit,
                     scope=scope, count=0, updated=True, reason=reason)
    reason = f"Incremental {field} partition transferred {len(part['ids']):,} rows. The rest of the layer was not downloaded."
    if limit:
        reason += " " + limit
    return dict(mode="incremental", incremental=True, partial=True, coverage=coverage, markFresh=False,
                coverageLimit=limit, scope=scope, reason=reason, url=prepared["url"], oidField=prepared["oid"],
                requested=requested, checked=_now(), transferBytes=meter.n, path=part["path"],
                idPath=part["idPath"], sha256=part["sha256"], idsSha256=part["idsSha256"], count=part["count"],
                fullReads=2, metaPath=part["metaPath"], metaSha256=part["metaSha256"],
                dataLastEditDate=prepared["clock"], editDateField=prepared["editField"],
                maxEdited=_max_attr(part["path"], prepared["business"]))


def _read_ids(prepared, ids, meter):
    """Feature download of an explicit key list. The caller supplies only the missing keys."""
    ids = sorted(set(ids))
    if not ids or any(type(i) is not int for i in ids):
        raise ArcInvalid("Missing-key fetch needs integer source keys")
    folder = Path(tempfile.mkdtemp(prefix=prepared["name"] + "-miss-", dir=prepared["root"]))
    id_file, rows_file = folder / "ids.json", folder / "features.jsonl"
    encoded = _encode(ids)
    with id_file.open("xb") as out:
        out.write(encoded)
        out.flush()
        os.fsync(out.fileno())
    filters = [{"where": "1=1"}]
    options, required, size = prepared["options"], prepared["required"], prepared["size"]
    scan = (prepared["query"], filters, prepared["oid"], ids, options, required, size)
    with rows_file.open("xb") as out:
        content = _scan(*scan, output=out, meter=meter)
        out.flush()
        os.fsync(out.fileno())
    if _scan(*scan, meter=meter) != content:
        raise ArcInvalid("Missing-key read changed between passes")
    with rows_file.open("rb") as inp:
        if hashlib.file_digest(inp, "sha256").hexdigest() != content:
            raise ArcInvalid("Staged missing-key rows failed readback")
    return dict(path=str(rows_file), sha256=content, idPath=str(id_file),
                idsSha256=hashlib.sha256(encoded).hexdigest(), count=len(ids))


def _full_from_index(prepared, meter, installed_ids):
    """Full update for a source with no change signal: fetch only keys the kept index shows missing."""
    requested = _now()
    folder = Path(tempfile.mkdtemp(prefix=prepared["name"] + "-idx-", dir=prepared["root"]))
    meta = _write_meta(folder, prepared["metadata"])
    reason = ("No change signal. A full update fetches only the keys the kept index shows are missing. "
              "Counted and indexed. Not marked fresh.")
    indexed = _count_and_index(prepared, meter, requested, folder, meta, reason)
    if not indexed.get("countIndex"):
        return indexed
    if installed_ids is None:
        limit = ("No change signal. The installed source-key index is not stored, so this full update "
                 "did not download records and did not estimate which keys are missing. Not marked fresh.")
        indexed["reason"] = indexed["coverageLimit"] = limit
        return indexed
    if not isinstance(installed_ids, list) or any(type(i) is not int for i in installed_ids):
        raise ArcInvalid("Installed index is not a list of integer keys")
    have = set(installed_ids)
    source_ids = json.loads(Path(indexed["indexPath"]).read_text(encoding="utf-8"))
    missing = [i for i in source_ids if i not in have]
    if not missing:
        limit = ("No change signal. The kept index shows no missing keys. "
                 "No records were downloaded. Not marked fresh.")
        indexed["reason"] = indexed["coverageLimit"] = limit
        return indexed
    part = _read_ids(prepared, missing, meter)
    indexed.update(path=part["path"], sha256=part["sha256"], idPath=part["idPath"],
                   idsSha256=part["idsSha256"], count=part["count"], fullReads=2, partial=True,
                   missingKeys=len(missing), keepVintage=True, scope="missing keys from the kept index")
    indexed["flag"] = None
    indexed["reason"] = (f"Fetched {len(missing):,} keys the kept index showed were not installed. "
                         "Other records were not re-read and are not marked fresh.")
    return indexed


def collect(source, stage, mode="full", cursor=None, installed_ids=None):
    """Return a verified observation, never a decision about installed data."""
    if mode == "incremental":
        return _incremental(source, stage, cursor)
    if mode != "full":
        raise ArcInvalid("Unknown ArcGIS transfer mode")
    cursor = cursor or {}
    meter = _Meter()
    prepared = _prepare(dict(source, _stage=stage), meter)
    if _has_update_signal(prepared, cursor):
        return _full(source, stage)
    return _full_from_index(prepared, meter, installed_ids)
