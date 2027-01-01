"""Lea/Eddy source projections. All writes are private staged candidates.

This pass preserves the map's listings and all join/count invariants. A source
edit requiring a coordinated rebuild of derived products fails closed. Neither
the last successful check nor a count match establishes source equivalence.
"""
from collections import Counter, defaultdict
import csv
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import uuid
import zipfile
from xml.etree import ElementTree as ET

WELLS = "data/wells-points.js"
COUNTS = "data/status-counts.js"
FAC = "data/facilities.js"
OSE = "OSE-Overlay-QA/ose-layer.js"
SLO = "state-leases/slo-oil-gas-leases-lea-eddy.js"
SMA = "surface-ownership/blm-sma-lea-eddy.js"
ONRR = "data/onrr-holding.js"
EPOCH = dt.datetime(1970, 1, 1)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _physical(path):
    path = Path(path).absolute()
    require(os.name == "nt" and path.drive.upper() == "C:" and path.resolve(strict=True) == path,
            "A physical C: staging path is required")
    for part in (path, *path.parents):
        require(not part.lstat().st_file_attributes & 1024, "Staging reparse point refused")
    return path


def _read(path, name):
    text = path.read_text(encoding="utf-8-sig")
    prefix, equal, raw = text.partition("=")
    require(equal and re.sub(r"/\*.*?\*/", "", prefix, flags=re.S).strip() == "window." + name,
            f"{path.name}: missing window.{name} assignment")
    return json.loads(raw.strip().removesuffix(";"))


def _save(stage, name, value):
    out = stage / (uuid.uuid4().hex + ".js")
    with out.open("x", encoding="utf-8", newline="\n") as fp:
        fp.write("window." + name + "=")
        json.dump(value, fp, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
        fp.write(";\n")
        fp.flush()
        os.fsync(fp.fileno())
    require(_read(out, name) == value, f"{name}: staged data failed readback")
    return str(out)


def _result(counts, files=None, reason=None):
    return {"changed": bool(files), "files": files or {}, "counts": counts,
            "reason": reason or "Full source projection verified against all installed rows and joins."}


def _features(observation):
    # Independently verify ordered IDs and exact fetched bytes while projecting.
    path = _physical(observation["path"])
    ids = []
    digest = hashlib.sha256()
    oid = observation["oidField"]
    with path.open("rb") as stream:
        for line in stream:
            digest.update(line)
            feature = json.loads(line)
            key = feature["attributes"][oid]
            require(type(key) is int and (not ids or ids[-1] < key), "Duplicate or unordered source ID")
            ids.append(key)
            yield feature["attributes"], feature.get("geometry") or {}
    require(ids and len(ids) == observation["count"], "Staged source count is incomplete")
    require(digest.hexdigest() == observation["sha256"], "Staged content digest mismatch")
    encoded = (json.dumps(ids, separators=(",", ":")) + "\n").encode("ascii")
    require(hashlib.sha256(encoded).hexdigest() == observation["idsSha256"], "Staged ID digest mismatch")
    require(_physical(observation["idPath"]).read_bytes() == encoded, "Staged ID manifest mismatch")


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _xy(x, y, key, *, local=True):
    bounds = (-107, 31, -102, 35) if local else (-180, -90, 180, 90)
    require(_number(x) and _number(y) and bounds[0] <= x <= bounds[2] and bounds[1] <= y <= bounds[3],
            f"{key}: coordinates outside bounds ({x!r}, {y!r})")
    return x, y


def _date(ms):
    if ms is None:
        return None
    require(_number(ms), "Expected UTC epoch milliseconds")
    return (EPOCH + dt.timedelta(milliseconds=ms)).date().isoformat()


def _joined(old, new, layer):
    require(len(old) == len(new), f"{layer}: {len(new):,} rows vs {len(old):,} installed")
    if old.keys() != new.keys():
        raise ValueError(f"{layer}: join mismatch, {len(old.keys() - new.keys())} missing, "
                         f"{len(new.keys() - old.keys())} new identifiers")


def _wells(root, stage, obs):
    installed = _read(root / WELLS, "NM_WELLS_POINTS")
    old = {r[2]: r for r in installed}
    require(len(old) == len(installed) >= 50000 and all(len(r) == 14 for r in installed),
            "Installed well schema, count or API uniqueness failed")
    rows, counts = {}, {}
    for a, g in _features(obs):
        api = a["id"]
        require(isinstance(api, str) and re.fullmatch(r"30-0(15|25)-\d{5}", api), f"Bad API {api!r}")
        require(a["county"] in ("Lea", "Eddy"), f"{api}: unknown county")
        x, y = g.get("x"), g.get("y")
        # Only the exact pre-existing cancelled record may retain OCD's known bad coordinate.
        legacy = (api == "30-015-42844" and a["status"] == "Cancelled" and _number(x) and _number(y)
                  and [round(x, 5), round(y, 5)] == old.get(api, [])[:2] == [-103.61027, 36.48016])
        if not legacy:
            _xy(x, y, api)
        spud = _date(a["spud_date"])
        year = str(a["year_spudded"] or "").strip()
        year = int(year) if year.isdigit() and int(year) not in (1900, 9999) else None
        depths = []
        for key in ("measured_vertical_depth", "true_vertical_depth"):
            value = a[key]
            require(value is None or (_number(value) and int(value) == value), f"{api}: invalid depth")
            depths.append(None if value in (None, 0, 99999) else int(value))
        row = [round(x, 5), round(y, 5), api, a["name"], a["type"], a["status"], a["ogrid_name"],
               a["county"], a["ulstr"], spud if spud and spud[:4] not in ("1900", "9999") else None,
               year, *depths, (a["directional_status"] or "").strip() or None]
        if api in rows:
            require(rows[api] == row, f"{api}: conflicting duplicate API in source")
            continue
        rows[api] = row
        group = counts.setdefault(a["status"], {"Lea": 0, "Eddy": 0, "total": 0})
        group[a["county"]] += 1
        group["total"] += 1
    _joined(old, rows, "Wells")
    require(counts == _read(root / COUNTS, "NM_STATUS_COUNTS"), "Well status/county totals changed")
    inventory = _read(root / "sublayers/inventory.js", "NMSublayerInventory")
    for axis, i in (("status", 5), ("type", 4), ("direction", 13)):
        actual = Counter(row[i] or "— not recorded —" for row in rows.values())
        require(dict(actual) == inventory[axis], "Well inventory differs for " + axis)
    different = sum(old[k] != rows[k] for k in rows)
    require(not different, f"{different:,} well rows differ. Rebuild the dependent listings and verdicts together.")
    return _result({WELLS: len(rows), COUNTS: len(counts)})


def _county_index(root):
    # Bin edges by latitude. Same even-odd inclusion rule as refresh-hub-data.py.
    buckets = defaultdict(list)
    names = set()
    for item in _read(root / "data/counties.js", "NM_COUNTIES")["features"]:
        name = item["properties"]["name"].removesuffix(" County")
        names.add(name)
        geom = item["geometry"]
        polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
        for poly in polys:
            for ring in poly:
                require(ring and ring[0] == ring[-1], f"{name}: unclosed county boundary")
                for (x, y), (u, v) in zip(ring, ring[1:]):
                    for i in range(math.floor(min(y, v)*100), math.floor(max(y, v)*100) + 1):
                        buckets[i].append((name, x, y, u, v))
    require(names == {"Lea", "Eddy"}, "Missing Lea/Eddy county boundary")
    def lookup(x, y):
        hits = set()
        for name, x0, y0, x1, y1 in buckets[math.floor(y*100)]:
            if (y0 > y) != (y1 > y) and x < (x1-x0)*(y-y0)/(y1-y0) + x0:
                hits.symmetric_difference_update((name,))
        return "Lea" if "Lea" in hits else ("Eddy" if "Eddy" in hits else None)
    return lookup


def _facilities(root, stage, obs):
    installed = _read(root / FAC, "NM_FACILITIES")
    old = {f["properties"]["id"]: f for f in installed["features"]}
    require(len(old) == len(installed["features"]) >= 5000, "Installed facility ID/count gate failed")
    county_at = _county_index(root)
    district = {"Hobbs": "01", "Artesia": "02", "Aztec": "03", "Santa Fe": "04"}
    new, changed = {}, 0
    for a, g in _features(obs):
        key = a["id"]
        x, y = _xy(a["longitude"], a["latitude"], key)
        gx, gy = _xy(g.get("x"), g.get("y"), key)
        require(abs(gx-x) < .001 and abs(gy-y) < .001, f"{key}: geometry disagrees with published point")
        county = county_at(x, y)
        if not county:
            continue
        require(key in old and key not in new, f"{key}: missing or duplicate facility join")
        original = old[key]["properties"]
        x, y = round(x, 6), round(y, 6)
        match = re.search(r"\(([A-Za-z0-9]+)\)\s*$", a["type"] or "")
        p = {"id": key, "name": a["name"], "type_code": match.group(1) if match else None,
             "type": a["type"], "status": a["status"], "status_code": original["status_code"],
             "ogrid": str(a["ogrid"]) if a["ogrid"] is not None else None, "ogrid_name": a["ogrid_name"],
             "district": a["district"], "district_code": district.get(a["district"]),
             "county": county, "county_code": {"Lea":"25", "Eddy":"15"}[county], "ulstr": a["ulstr"],
             "latitude": y, "longitude": x, "effective_date": _date(a["effective_date"]),
             "last_edited_on": _date(a["last_edited_on"])}
        item = {"type":"Feature", "geometry":{"type":"Point", "coordinates":[x, y]}, "properties":p}
        if item != old[key]:
            prior = original["last_edited_on"]
            require({**item, "properties": {**p, "last_edited_on":prior}} == old[key],
                    f"{key}: facility listing or geometry changed. Dependent layers require a rebuild.")
            require(p["last_edited_on"] and (not prior or p["last_edited_on"] > prior),
                    f"{key}: facility edit date regressed")
            changed += 1
        new[key] = item
    _joined(old, new, "Facilities")
    counts = {FAC: len(new)}
    if not changed:
        return _result(counts)
    value = {**installed, "features": [new[key] for key in old]}
    return _result(counts, {FAC: _save(stage, "NM_FACILITIES", value)},
                   f"Verified {len(new):,} facility joins, {changed:,} newer edit dates.")


def _dump(ms):
    value = EPOCH + dt.timedelta(milliseconds=ms)
    return f"{value.month}/{value.day}/{value.year} {value.hour % 12 or 12}:{value:%M:%S} " + (
        "AM" if value.hour < 12 else "PM")


def _date_label(value):
    names = "January February March April May June July August September October November December".split()
    return f"{names[value.month-1]} {value.day}, {value.year}"


def _text_candidate(stage, value, suffix):
    path = stage / (uuid.uuid4().hex + suffix)
    raw = value.encode("utf-8")
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    require(path.read_bytes() == raw, "Candidate readback failed")
    return str(path)


def _ose(root, stage, obs):
    installed = _read(root / OSE, "OSE_LOCAL")
    old = {(r["pod_file"], r["pod_rec_nb"]): r for r in installed}
    require(len(old) == len(installed) > 0, "OSE duplicate installed POD join")
    county_at = _county_index(root)
    new, pulled, kept, zones = {}, Counter(), Counter(), Counter()
    for a, g in _features(obs):
        name = {"ED": "Eddy", "LE": "Lea"}[a["county"]]
        pulled[name] += 1
        key = a["pod_file"], str(a["pod_rec_nb"])
        require(a["pod_rec_nb"] is not None, "OSE missing record number")
        if not g or g.get("x") is None:
            require(key not in old, f"OSE {key}: mapped record lost coordinates")
            continue
        x, y = _xy(g["x"], g["y"], key, local=False)
        if county_at(x, y) != name:
            continue
        _xy(x, y, key)
        require(key in old and key not in new, f"OSE {key}: missing or duplicate POD join")
        record = {
            "objectid": str(a["FID"]), "pod_file": key[0], "pod_rec_nb": key[1],
            "county_record": name.upper(), "county_geometry": name.upper(),
            "use_of_wel": a["use_of_wel"], "pod_status": a["pod_status"], "datum": a["datum"],
            "utm_zone": int(a["utm_zone"]) if a["utm_zone"] else None,
            "easting": float(a["easting"]) if a["easting"] is not None else None,
            "northing": float(a["northing"]) if a["northing"] is not None else None,
            "xy_source": a["xy_source"], "xy_accuracy": a["xy_accurac"], "utm_accuracy": a["utm_accura"],
            "dump_date": _dump(a["dump_date"]), "longitude_nad83": round(x, 8), "latitude_nad83": round(y, 8)}
        require({**record, "dump_date": old[key]["dump_date"]} == old[key],
                f"OSE {key}: mapped attributes, ID or coordinates changed")
        new[key] = record
        kept[name] += 1
        zones[f"{record['datum']} / {record['utm_zone']}"] += 1
    _joined(old, new, "OSE diversions")
    counts = {OSE: len(new)}
    if new == old:
        return _result(counts)
    def stamp(data):
        stamps = {r["dump_date"] for r in data.values()}
        require(len(stamps) == 1, "OSE mixed snapshot dates")
        return dt.datetime.strptime(stamps.pop(), "%m/%d/%Y %I:%M:%S %p")
    before, after = stamp(old), stamp(new)
    require(after > before, "OSE snapshot date regressed")
    code = "OSE-Overlay-QA/integrated-ose.js"
    info = "OSE-Overlay-QA/coverage.json"
    script = (root / code).read_text(encoding="utf-8-sig")
    previous, label = _date_label(before), _date_label(after)
    require(script.count(previous) >= 4, "OSE date labels incomplete")
    script = script.replace(previous, label)
    link = "coverage.href='" + info + "'"
    replacement = "coverage.href=window.LeaFreshPath('" + info + "')"
    require(link in script or replacement in script, "OSE coverage link missing")
    script = script.replace(link, replacement)
    coverage = json.loads((root / info).read_text(encoding="utf-8-sig"))
    for name in ("Lea", "Eddy"):
        for field, value in (("county_code_rows", pulled[name]), ("plotted", kept[name]),
                             ("outside_or_county_disagrees", pulled[name]-kept[name])):
            key = name.upper() + "_" + field
            require(coverage["counts"][key] == value, f"OSE coverage changed for {key}")
    # The authoritative query covers only two counties, never advance the statewide vintage.
    if "statewide_service_rows" in coverage["counts"]:
        coverage.setdefault("statewide_count_as_of", coverage.get("catalog_as_of"))
    coverage.pop("source_csv_sha256", None)
    coverage.update(snapshot_dump_dates={next(iter(new.values()))["dump_date"]:len(new)},
                    source_csv="OSE Points of Diversion FeatureServer, Lea/Eddy query",
                    source_jsonl_sha256=obs["sha256"], datum_zone=dict(zones),
                    catalog_as_of=dt.datetime.now(dt.timezone.utc).date().isoformat())
    return _result(counts, {OSE: _save(stage, "OSE_LOCAL", [new[k] for k in old]),
                            code: _text_candidate(stage, script, ".js"),
                            info: _text_candidate(stage, json.dumps(coverage, indent=1) + "\n", ".json")},
                   f"OSE snapshot {label}. All {len(new):,} POD joins and county totals verified.")


def _rings(geometry):
    require(geometry["type"] in ("Polygon", "MultiPolygon"), "Expected polygon geometry")
    groups = geometry["coordinates"]
    return groups if geometry["type"] == "Polygon" else [r for poly in groups for r in poly]


def _boundary(ring, digits):
    # Independent of ring start, winding or order; retain every mapped vertex.
    points = []
    for coord in ring:
        x, y = _xy(*coord[:2], "Polygon vertex", local=False)
        pt = round(x, digits), round(y, digits)
        if not points or pt != points[-1]:
            points.append(pt)
    require(len(points) >= 4 and points[0] == points[-1], "Unclosed or collapsed polygon")
    points.pop()
    require(len(set(points)) >= 3, "Degenerate polygon")
    smallest = min(points)
    return min(tuple(order[i:] + order[:i]) for order in (points, points[::-1])
               for i, p in enumerate(order) if p == smallest)


def _polygon_key(attrs, rings, digits):
    return json.dumps(attrs, sort_keys=True, allow_nan=False), tuple(sorted(_boundary(r, digits) for r in rings))


def _state_leases(root, stage, obs):
    try:
        from shapely.geometry import Polygon, shape
        from shapely.prepared import prep
    except ImportError as exc:
        raise NotImplementedError("SLO needs Shapely to verify county intersections") from exc
    areas = [prep(shape(f["geometry"])) for f in _read(root / "data/counties.js", "NM_COUNTIES")["features"]]
    require(len(areas) == 2, "SLO county clips unavailable")
    installed = _read(root / SLO, "NM_STATE_LEASES")["features"]
    # Some UNIQUEKEY values repeat on distinct, valid lease tracts.
    old = Counter(_polygon_key(f["properties"], _rings(f["geometry"]), 6) for f in installed)
    new = Counter()
    retained = 0
    for a, g in _features(obs):
        rings = g["rings"]
        require(rings and a["UNIQUEKEY"], "SLO invalid tract")
        attrs = {"id":a["UNIQUEKEY"], "status":a["STATUS"], "acres":a["LSE_ACRG"],
                 "eff":_date(a["VEREFF_DTE"]), "lessee":a["OGRID_NAM"], "ogrid":a["OGRID_CDE"]}
        key = _polygon_key(attrs, rings, 6)
        touches = False
        nonsimple = 0
        for ring in rings:
            require(len(ring) >= 4 and ring[0] == ring[-1], "SLO ring closure failed")
            polygon = Polygon([p[:2] for p in ring])
            require(polygon.area > 0, "SLO zero-area boundary")
            nonsimple += int(not polygon.is_valid)
            touches |= any(area.intersects(polygon) for area in areas)
        if not touches:
            continue
        if nonsimple:
            # Some published SLO boundaries touch themselves. Accept only the
            # exact existing attributes and complete ring multiset. Never
            # repair, simplify or install an invalid replacement polygon.
            require(old[key] > new[key], f"{a['UNIQUEKEY']}: new invalid SLO topology")
            retained += nonsimple
        require(_number(attrs["acres"]) and attrs["acres"] >= 0, "SLO acreage invalid")
        require((_date(a["VERTRM_DTE"]) or "").startswith("9999-12-31"), "SLO termination convention changed")
        new[key] += 1
    require(sum(new.values()) == len(installed) > 0, f"SLO {sum(new.values())} vs {len(installed)} tracts")
    require(old == new, "SLO tract joins, geometry or lease listings changed. Rebuild dependent layers together.")
    return _result({SLO:len(installed)}, reason=f"All {len(installed):,} tracts and mapped boundaries match. "
                   f"{retained} pre-existing non-simple rings retained without replacement.")



# Geometry routines from the map's Addendum-QA/make_sma_layer.py. Preserve its
# Douglas-Peucker splits, Sutherland-Hodgman clip and rounding exactly. The QA
# sampling grid is unnecessary here because we compare EVERY clipped boundary.
TOL = 0.0005


def bbox(r):
    xs = [p[0] for p in r]; ys = [p[1] for p in r]
    return (min(xs), min(ys), max(xs), max(ys))

def area(r):
    return sum(r[i][0] * r[i + 1][1] - r[i + 1][0] * r[i][1] for i in range(len(r) - 1)) / 2

def dp(pts, tol):
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts); keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = pts[a]; bx, by = pts[b]
        dx, dy = bx - ax, by - ay; L = math.hypot(dx, dy)
        best, idx = -1.0, -1
        for i in range(a + 1, b):
            px, py = pts[i]
            d = abs(dy * px - dx * py + bx * ay - by * ax) / L if L > 0 else math.hypot(px - ax, py - ay)
            if d > best:
                best, idx = d, i
        if best > tol:
            keep[idx] = True; stack.append((a, idx)); stack.append((idx, b))
    return [p for p, k in zip(pts, keep) if k]

def simplify_ring(r):
    # closed ring: split at the vertex farthest from the first so DP keeps shape
    r = r[:-1] if r[0] == r[-1] else r
    if len(r) < 4:
        return None
    far = max(range(len(r)), key=lambda i: (r[i][0] - r[0][0]) ** 2 + (r[i][1] - r[0][1]) ** 2)
    a = dp(r[:far + 1], TOL); b = dp(r[far:] + [r[0]], TOL)
    out = a[:-1] + b[:-1]
    return out + [out[0]] if len(out) >= 3 else None

def clip_rect(ring, rect):
    x0, y0, x1, y1 = rect
    pts = ring[:-1]
    for inside, inter in (
        (lambda p: p[0] >= x0, lambda p, q: (x0, p[1] + (q[1] - p[1]) * (x0 - p[0]) / (q[0] - p[0]))),
        (lambda p: p[0] <= x1, lambda p, q: (x1, p[1] + (q[1] - p[1]) * (x1 - p[0]) / (q[0] - p[0]))),
        (lambda p: p[1] >= y0, lambda p, q: (p[0] + (q[0] - p[0]) * (y0 - p[1]) / (q[1] - p[1]), y0)),
        (lambda p: p[1] <= y1, lambda p, q: (p[0] + (q[0] - p[0]) * (y1 - p[1]) / (q[1] - p[1]), y1)),
    ):
        if not pts:
            return None
        out = []
        for i in range(len(pts)):
            cur, prev = pts[i], pts[i - 1]
            ci, pi = inside(cur), inside(prev)
            if ci:
                if not pi:
                    out.append(inter(prev, cur))
                out.append(cur)
            elif pi:
                out.append(inter(prev, cur))
        pts = out
    if len(pts) < 3:
        return None
    pts = [(round(x, 5), round(y, 5)) for x, y in pts]
    ded = [pts[0]] + [p for i, p in enumerate(pts[1:], 1) if p != pts[i - 1]]
    if ded[0] == ded[-1]:
        ded = ded[:-1]
    if len(ded) < 3:
        return None
    ring = [list(p) for p in ded] + [list(ded[0])]
    return ring if abs(area(ring)) > 1e-9 else None



def _surface(root, stage, obs):
    counties = _read(root / "data/counties.js", "NM_COUNTIES")["features"]
    boxes = {f["properties"]["name"]: bbox(f["geometry"]["coordinates"][0]) for f in counties}
    e, l = boxes["Eddy County"], boxes["Lea County"]
    rects = [e, (e[2], l[1], l[2], l[3]), (l[0], e[3], e[2], l[3])]
    rects = [r for r in rects if r[2] > r[0] and r[3] > r[1]]
    categories = {"BLM":"BLM", "ST":"State", "STATE":"State", "SLO":"State", "PVT":"Private",
                  "USFS":"USFS", "NPS":"NPS", "DOD":"DoD", "USBR":"USBR"}
    original = _read(root / SMA, "NM_SURFACE_OWNERSHIP")
    require(original["fillRule"] == "evenodd", "SMA fill rule changed")
    old = Counter(_polygon_key(f["properties"], _rings(f["geometry"]), 5) for f in original["features"])
    new, seen = Counter(), set()
    for a, g in _features(obs):
        props = {key:a[key] for key in ("ADMIN_AGENCY_CODE", "ADMIN_UNIT_NAME", "ADMIN_DEPT_CODE")}
        code = props["ADMIN_AGENCY_CODE"]
        require(g["rings"] and code and code not in seen, "SMA missing or duplicate agency")
        seen.add(code)
        props["category"] = categories.get(code, "Other federal")
        output = []
        for ring in g["rings"]:
            require(len(ring) >= 4 and ring[0] == ring[-1], "SMA unclosed agency polygon")
            for vertex in ring:
                _xy(*vertex[:2], "SMA", local=False)
            box = bbox(ring)
            clips = [r for r in rects if box[2] >= r[0] and box[0] <= r[2]
                     and box[3] >= r[1] and box[1] <= r[3]]
            if not clips:
                continue
            simplified = simplify_ring(ring)
            if simplified:
                for rect in clips:
                    clipped = clip_rect(simplified, rect)
                    if clipped:
                        output.append(clipped)
        if output:
            new[_polygon_key(props, output, 5)] += 1
    require(sum(old.values()) == sum(new.values()) >= 5, "SMA agency count changed")
    require(old == new, "SMA agency or polygon changes need a coordinated rebuild")
    return _result({SMA:sum(old.values())})


def _sheet(path):
    """Read just columns B:D of the first ONRR bridge sheet, never execute workbook code."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(path) as archive:
        require(sum(i.file_size for i in archive.infolist()) <= 512*1024*1024, "Oversized ONRR workbook")
        shared = []
        if "xl/sharedStrings.xml" in archive.namelist():
            with archive.open("xl/sharedStrings.xml") as strings:
                for _, elem in ET.iterparse(strings):
                    if elem.tag == ns + "si":
                        shared.append("".join(t.text or "" for t in elem.iter(ns + "t")))
                        elem.clear()
        with archive.open("xl/worksheets/sheet1.xml") as sheet:
            for _, row in ET.iterparse(sheet):
                if row.tag != ns + "row":
                    continue
                values = {}
                for cell in row.findall(ns + "c"):
                    col = re.sub("[0-9]", "", cell.attrib["r"])
                    if col not in ("B", "C", "D"):
                        continue
                    kind = cell.get("t", "n")
                    value = cell.findtext(ns + "v")
                    if kind == "s" and value:
                        value = shared[int(value)]
                    elif kind == "inlineStr":
                        value = "".join(t.text or "" for t in cell.iter(ns + "t"))
                    elif kind == "n" and value:
                        number = float(value)
                        value = str(int(number) if number.is_integer() else number)
                    values[col] = (value or "").strip().upper()
                yield tuple(values.get(k, "") for k in "BCD")
                row.clear()


def _onrr(root, stage, obs):
    files = {key:_physical(path) for key, path in obs["inputs"].items()}
    require(set(files) == {"XREF.txt", "ALwState.xlsx", "saaname.xlsx"}, "Incomplete ONRR source set")
    leases, agreements = {}, {}
    for i, (_, code, serial) in enumerate(_sheet(files["ALwState.xlsx"])):
        if i >= 6 and code and serial:
            leases[code] = serial
    for i, (first, second, serial) in enumerate(_sheet(files["saaname.xlsx"])):
        if i >= 8 and serial:
            for code in (first, second):
                if code:
                    agreements[code] = serial
    require(leases and agreements, "ONRR crosswalk schema or IDs missing")
    def ids(name):
        data = _read(root / ("data/" + name + ".js"), "NM_" + name.upper())
        return {f["properties"]["nr"] for f in data["features"]}
    ag, pa, ls = ids("agreements"), ids("participating"), ids("leases")
    require(ag and pa and ls, "Missing ONRR agreement, PA or lease identifiers")
    installed = _read(root / ONRR, "NM_ONRR_HOLDING")
    fields = ("agreement", "kind", "onrr_agreement_nbr", "agreement_agency_nbr", "onrr_lease_nbr",
              "contract_name", "contract_type", "pa_form_name", "subdivision", "lease_agency",
              "lease_mlrs", "lease_in_map", "area_pct", "area_amount", "status", "eff_date")
    out = stage / (uuid.uuid4().hex + ".csv")
    count = 0
    matched = defaultdict(list)
    with files["XREF.txt"].open("r", encoding="utf-8-sig", newline="") as infile, \
            out.open("x", encoding="utf-8", newline="") as output:
        reader = csv.DictReader(infile, delimiter="|")
        writer = csv.writer(output)
        writer.writerow(fields)
        for row in reader:
            cn = row["Contract Number"].strip().upper()
            aan = row["Agreement Agency Number"].strip().upper()
            key = next((k for k in (cn, aan, agreements.get(cn), agreements.get(aan))
                        if k and (k in ag or k in pa)), None)
            if not key:
                continue
            agency = row["Lease Agency Number"].strip().upper()
            lease = agency if agency in ls else leases.get(agency, "")
            kind = "PA" if key in pa else "AGREEMENT"
            writer.writerow((key, kind, cn, aan, row["Related Con Nbr"].strip().upper(), row["Contract Name"],
                             row["Contract Type"], row["PA/Form Name"], row["Subdivision Number"], agency,
                             lease, lease in ls, row["Area Percentage"], row["Area Amount"], row["Status"],
                             row["Con XRef Eff Date"]))
            count += 1
            if row["Status"] == "A" and lease in ls:
                matched[kind, key].append([lease, count + 1, agency, row["Subdivision Number"]])
    require(count == installed["extractRows"] >= 5000,
            f"ONRR extract has {count:,} vs {installed['extractRows']:,} installed rows")
    with out.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    require(checksum == installed["extractSha256"].lower(),
            "ONRR association extract changed. The dependent holdings and verdicts must be rebuilt together.")
    for key, case in installed["cases"].items():
        if case["source"] == "ONRR":
            require(case["leases"] == matched[case["kind"], key], f"ONRR lease join mismatch for {key}")
    return _result({ONRR:len(installed["cases"]), "associationRows":count},
                   reason=f"All three ONRR inputs rebuild the pinned {count:,}-row extract. Lease joins verified.")


def reconcile(source, observation, root, stage):
    handlers = {"wells": _wells, "facilities": _facilities, "ose": _ose, "state_leases": _state_leases,
                "surface_ownership": _surface, "onrr": _onrr}
    handler = handlers.get(source["id"])
    if not handler:
        raise NotImplementedError("No verified conversion to the installed layer format")
    try:
        return handler(root, _physical(stage), observation)
    except (KeyError, TypeError, IndexError, OverflowError, AttributeError) as error:
        raise ValueError(f"{source['id']}: schema or join failure ({error})") from error
