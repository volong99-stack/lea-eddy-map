"""Refresh the PUBLIC map's layers from their live services.

Wells: replaces data/wells-points.js and data/status-counts.js with the
OCD GIS Wells_Public service's current publication for Lea and Eddy
counties. Also refreshed on the same run (added 2026-12-27 every layer that has a live source is dynamic):
  facilities        OCD GIS Facilities_Public   -> data/facilities.js
  state_leases      NM SLO ArcGIS FeatureServer -> state-leases/slo-*.js
                    (converted by the build's Leases-QA/make_state_leases.py)
  surface_ownership BLM Natl SMA MapServer      -> surface-ownership/blm-sma-*.js
                    (converted by the build's Addendum-QA/make_sma_layer.py)
  ose               OSE Points of Diversion FS  -> OSE-Overlay-QA/ose-layer.js
The public package updates this map only. Each layer keeps its last good files independently. The optional refresh checks OCD standing after holding records.
A layer whose pull or conversion fails keeps its previous file and its
previous status entry; the failure is logged.

Usage: refresh-hub-data.py [--dry-run] [--url LAYER_URL]
Exit:  0 success (or another run holds the lock), 2 offline,
       3 validation failed, 4 any other error.
--dry-run writes no file at all.
"""
import argparse
import datetime as dt
import http.client
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(os.path.dirname(HERE), "data")
WELLS = os.path.join(DATA, "wells-points.js")
COUNTS = os.path.join(DATA, "status-counts.js")
STATUS = os.path.join(HERE, "data-status.js")
LOG = os.path.join(HERE, "refresh-log.txt")
LOCK = os.path.join(HERE, "refresh.lock")
BACKUP = os.path.join(HERE, "backup")

# Other map copies that must receive the same refreshed files (each root
# holds data/ and update-data/ subfolders like this copy). A root that is
# not present is skipped and the skip is logged.
MIRROR_ROOTS = []

URL = ("https://gis.emnrd.nm.gov/arcgis/rest/services/OCDView/"
       "Wells_Public/FeatureServer/0")
FACILITIES_URL = ("https://gis.emnrd.nm.gov/arcgis/rest/services/OCDView/"
                  "Facilities_Public/FeatureServer/0")
SLO_URL = ("https://services5.arcgis.com/f4lpEvI6fkgVYigk/arcgis/rest/"
           "services/NM_SLO_Active_Oil_and_Gas_Leases/FeatureServer/3")
SMA_URL = ("https://gis.blm.gov/arcgis/rest/services/lands/"
           "BLM_Natl_SMA_Cached_without_PriUnk/MapServer/1")
OSE_URL = ("https://services2.arcgis.com/qXZbWTdPDbTjl7Dy/arcgis/rest/"
           "services/Points_of_Diversion/FeatureServer/0")
WHERE = "county IN ('Lea','Eddy')"
FIELDS = ("id,name,type,status,ogrid_name,county,ulstr,spud_date,year_spudded,"
          "measured_vertical_depth,true_vertical_depth,directional_status")
PAGE = 6000            # the layer's maxRecordCount
WORKERS = 4
TIMEOUT = 90
CONNECT_TRIES = 3      # WiFi may still be connecting just after logon
CONNECT_WAIT = 15
LOCK_STALE = 30 * 60
KEEP_BACKUPS = 5

MIN_ROWS = 50000
MAX_DRIFT = 0.10
API_RE = re.compile(r"30-0(15|25)-\d{5}")
LON, LAT = (-107, -102), (31, 35)
# OCD publishes this cancelled well at an impossible latitude (its ULSTR is
# M-23-26S-31E). It was already in the bundled file. Only this API at exactly
# this position is excused; any other out-of-area coordinate fails the gate.
KNOWN_BAD_COORDS = {"30-015-42844": (-103.61027, 36.48016)}

# OCD's "no value" markers, stored as null in wells-points.js.
NO_YEAR = {1900, 9999}
NO_DEPTH = {0, 99999}
EPOCH = dt.datetime(1970, 1, 1)


class Offline(Exception):
    pass


class Invalid(Exception):
    pass


def say(text):
    if sys.stdout is not None:      # None under pythonw.exe
        try:
            print(text, flush=True)
        except (OSError, ValueError):
            pass


def now_iso():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------- source ----------

def query(url, **params):
    params = {"where": WHERE, "f": "json", **params}
    request = urllib.request.Request(
        url.rstrip("/") + "/query?" + urllib.parse.urlencode(params),
        headers={"User-Agent": "Mozilla/5.0 (compatible; map-data-refresh/1.0)"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            body = response.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} from source") from e
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLCertVerificationError):
            raise RuntimeError("source TLS certificate rejected") from e
        raise Offline(str(e.reason)) from e
    except (socket.timeout, ConnectionError, http.client.HTTPException) as e:
        raise Offline(str(e) or type(e).__name__) from e
    try:
        result = json.loads(body)
    except ValueError as e:
        raise RuntimeError("source reply was not JSON") from e
    if "error" in result:
        error = result["error"]
        raise RuntimeError(f"source error {error.get('code')}: {error.get('message')}")
    return result


def pull(url):
    for attempt in range(1, CONNECT_TRIES + 1):
        try:
            expected = query(url, returnCountOnly="true")["count"]
            break
        except Offline:
            if attempt == CONNECT_TRIES:
                raise
            time.sleep(CONNECT_WAIT)

    def page(offset):
        return query(url, outFields=FIELDS, returnGeometry="true", outSR=4326,
                     orderByFields="OBJECTID ASC", resultOffset=offset,
                     resultRecordCount=PAGE)["features"]

    with ThreadPoolExecutor(WORKERS) as pool:
        features = [f for part in pool.map(page, range(0, expected, PAGE)) for f in part]
    if len(features) != expected:
        raise Invalid(f"pulled {len(features)} of {expected} source records")
    return features


# ---------- rows ----------

def to_row(feature):
    a, g = feature["attributes"], feature.get("geometry") or {}
    try:
        lon, lat = round(float(g["x"]), 5), round(float(g["y"]), 5)
    except (KeyError, TypeError, ValueError):
        lon = lat = None            # rejected by the gate
    text = str(a["year_spudded"] or "").strip()
    year = int(text) if text.isdigit() and int(text) not in NO_YEAR else None
    spud = None
    if a["spud_date"] is not None:
        day = EPOCH + dt.timedelta(milliseconds=a["spud_date"])
        if day.year not in NO_YEAR:
            spud = day.strftime("%Y-%m-%d")

    def depth(value):
        return None if value is None or value in NO_DEPTH else int(value)

    return [lon, lat, a["id"], a["name"], a["type"], a["status"],
            a["ogrid_name"], a["county"], a["ulstr"], spud, year,
            depth(a["measured_vertical_depth"]), depth(a["true_vertical_depth"]),
            (a["directional_status"] or "").strip() or None]


def dedupe(rows):
    first = {}
    for row in rows:
        first.setdefault(row[2], row)
    return list(first.values())


def validate(rows, current_count):
    if len(rows) < MIN_ROWS:
        raise Invalid(f"only {len(rows)} rows (minimum {MIN_ROWS})")
    if abs(len(rows) - current_count) > MAX_DRIFT * current_count:
        raise Invalid(f"{len(rows)} rows is over 10% from current {current_count}")
    for row in rows:
        lon, lat, api = row[:3]
        if not API_RE.fullmatch(api or ""):
            raise Invalid(f"bad API {api!r}")
        inside = (lon is not None and LON[0] <= lon <= LON[1]
                  and LAT[0] <= lat <= LAT[1])
        if not inside and KNOWN_BAD_COORDS.get(api) != (lon, lat):
            raise Invalid(f"{api} coordinates outside area: {lon}, {lat}")


# ---------- files ----------

def read_js(path):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    return json.loads(text[text.index("=") + 1:].strip().rstrip(";"))


def wells_bytes(rows):
    return ("window.NM_WELLS_POINTS=" + json.dumps(rows, separators=(",", ":"))
            + ";\n").encode("utf-8")


def counts_bytes(rows):
    counts = {}
    for row in rows:
        entry = counts.setdefault(row[5], {"Lea": 0, "Eddy": 0, "total": 0})
        entry[row[7]] += 1
        entry["total"] += 1
    return ("window.NM_STATUS_COUNTS=" + json.dumps(counts, indent=1)
            + ";\n").encode("utf-8")


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def write_atomic(path, content):
    temp = path + ".tmp"
    try:
        with open(temp, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(5):
            try:
                os.replace(temp, path)
                return
            except PermissionError:     # briefly held by a browser or scanner
                if attempt == 4:
                    raise
                time.sleep(1)
    finally:
        if os.path.exists(temp):
            os.remove(temp)


def back_up(path, content, stamp, backup_dir=BACKUP):
    os.makedirs(backup_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(path))[0]
    write_atomic(os.path.join(backup_dir, f"{stem}-{stamp}.js"), content)
    ours = re.compile(re.escape(stem) + r"-\d{8}-\d{6}\.js")
    for name in sorted(filter(ours.fullmatch, os.listdir(backup_dir)))[:-KEEP_BACKUPS]:
        os.remove(os.path.join(backup_dir, name))


def install_to(data_dir, backup_dir, wells, counts, stamp):
    """Back up and replace the data pair in one map copy.

    Returns False if that copy already holds exactly these bytes."""
    wells_path = os.path.join(data_dir, "wells-points.js")
    counts_path = os.path.join(data_dir, "status-counts.js")
    old_wells, old_counts = read_bytes(wells_path), read_bytes(counts_path)
    if (old_wells, old_counts) == (wells, counts):
        return False        # keeps older versions from being rotated out
    back_up(wells_path, old_wells, stamp, backup_dir)
    back_up(counts_path, old_counts, stamp, backup_dir)
    write_atomic(wells_path, wells)
    try:
        write_atomic(counts_path, counts)
    except OSError:
        write_atomic(wells_path, old_wells)      # keep the pair consistent
        raise
    return True


def install(wells, counts):
    """Write the refreshed pair to this copy and every mirror copy.

    Returns False only if no copy changed."""
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    written = install_to(DATA, BACKUP, wells, counts, stamp)
    for root in MIRROR_ROOTS:
        data_dir = os.path.join(root, "data")
        if not os.path.isdir(data_dir):
            log(f"mirror skipped (not present): {root}")
            continue
        backup_dir = os.path.join(root, "update-data", "backup")
        if install_to(data_dir, backup_dir, wells, counts, stamp):
            written = True
    return written


# ---------- additional live layers (added 2026-12-27) ----------

BUILD_ROOT = os.path.dirname(HERE)
STAGING = os.path.join(HERE, "staging")
ALL_ROOTS = [BUILD_ROOT] + MIRROR_ROOTS


def arcgis(url, params, fmt="json"):
    """One ArcGIS REST request; returns the parsed reply."""
    request = urllib.request.Request(
        url.rstrip("/") + "?" + urllib.parse.urlencode(params),
        headers={"User-Agent": "Mozilla/5.0 (compatible; map-data-refresh/1.0)"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            body = response.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} from {url}") from e
    except urllib.error.URLError as e:
        if isinstance(e.reason, ssl.SSLCertVerificationError):
            raise RuntimeError("source TLS certificate rejected") from e
        raise Offline(str(e.reason)) from e
    except (socket.timeout, ConnectionError, http.client.HTTPException) as e:
        raise Offline(str(e) or type(e).__name__) from e
    result = json.loads(body)
    if isinstance(result, dict) and "error" in result:
        error = result["error"]
        raise RuntimeError(f"source error {error.get('code')}: {error.get('message')}")
    return result


def arcgis_count(url, where, envelope=None):
    params = {"where": where, "returnCountOnly": "true", "f": "json"}
    if envelope:
        params.update({"geometry": ",".join(str(v) for v in envelope),
                       "geometryType": "esriGeometryEnvelope",
                       "spatialRel": "esriSpatialRelIntersects", "inSR": 4326})
    return arcgis(url + "/query", params)["count"]


def geojson_pull(url, where, out_fields, envelope=None, page=2000):
    """Paginated GeoJSON pull; returns the feature list."""
    expected = arcgis_count(url, where, envelope)
    features = []
    offset = 0
    while offset < expected:
        params = {"where": where, "outFields": out_fields, "returnGeometry": "true",
                  "outSR": 4326,
                  "resultOffset": offset, "resultRecordCount": page, "f": "geojson"}
        if envelope:
            params.update({"geometry": ",".join(str(v) for v in envelope),
                           "geometryType": "esriGeometryEnvelope",
                           "spatialRel": "esriSpatialRelIntersects", "inSR": 4326})
        part = arcgis(url + "/query", params)
        batch = part.get("features") or []
        if not batch:
            break
        features.extend(batch)
        offset += len(batch)
    if len(features) != expected:
        raise Invalid(f"pulled {len(features)} of {expected} records from {url}")
    return features


def load_counties():
    """{name: [rings]} for Lea and Eddy from this copy's data/counties.js."""
    data = read_js(os.path.join(DATA, "counties.js"))
    counties = {}
    for feature in data["features"]:
        name = feature["properties"]["name"].replace(" County", "")
        geom = feature["geometry"]
        polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
        counties[name] = [ring for poly in polys for ring in poly]
    return counties


def county_bboxes(counties):
    boxes = {}
    for name, rings in counties.items():
        xs = [p[0] for ring in rings for p in ring]
        ys = [p[1] for ring in rings for p in ring]
        boxes[name] = (min(xs), min(ys), max(xs), max(ys))
    return boxes


def _in_ring(lon, lat, ring):
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def point_county(lon, lat, counties):
    """Even-odd over all rings of each county (holes are separate rings)."""
    for name in ("Lea", "Eddy"):
        rings = counties.get(name) or []
        if sum(1 for ring in rings if _in_ring(lon, lat, ring)) % 2 == 1:
            return name
    return None


def _seg_cross(a, b, c, d):
    def orient(p, q, r):
        v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return 0 if v == 0 else (1 if v > 0 else -1)
    o1, o2, o3, o4 = orient(a, b, c), orient(a, b, d), orient(c, d, a), orient(c, d, b)
    return o1 != o2 and o3 != o4


def geom_intersects_county(geom, rings):
    """True if a Polygon/MultiPolygon touches the county (vertex, containment,
    or edge crossing)."""
    polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    county_pts = [p for ring in rings for p in ring]
    for poly in polys:
        for ring in poly:
            for lon, lat in ring:
                if sum(1 for cr in rings if _in_ring(lon, lat, cr)) % 2 == 1:
                    return True
        for clon, clat in county_pts:
            if sum(1 for ring in poly if _in_ring(clon, clat, ring)) % 2 == 1:
                return True
        for ring in poly:
            for i in range(len(ring) - 1):
                for cr in rings:
                    for j in range(len(cr) - 1):
                        if _seg_cross(ring[i], ring[i + 1], cr[j], cr[j + 1]):
                            return True
    return False


def check_drift(new_count, current_count, layer):
    if current_count and abs(new_count - current_count) > MAX_DRIFT * current_count:
        raise Invalid(f"{layer}: {new_count} records is over 10% from current {current_count}")


def install_file(rel_path, content, stamp):
    """Back up and replace one file in this copy and every mirror copy."""
    written = False
    for root in ALL_ROOTS:
        path = os.path.join(root, rel_path)
        if not os.path.isdir(os.path.dirname(path)):
            log(f"install skipped (not present): {path}")
            continue
        old = read_bytes(path) if os.path.exists(path) else None
        if old == content:
            continue
        if old is not None:
            back_up(path, old, stamp, os.path.join(root, "update-data", "backup"))
        write_atomic(path, content)
        written = True
    return written


def install_status(content):
    write_atomic(STATUS, content)
    for root in MIRROR_ROOTS:
        mirror_status = os.path.join(root, "update-data", "data-status.js")
        if not os.path.isdir(os.path.dirname(mirror_status)):
            continue
        try:
            write_atomic(mirror_status, content)
        except OSError:
            log(f"mirror status write failed: {root}")


# ----- facilities: OCD GIS Facilities_Public -> data/facilities.js -----

DISTRICT_CODES = {"Hobbs": "01", "Artesia": "02", "Aztec": "03", "Santa Fe": "04"}
COUNTY_CODES = {"Eddy": "15", "Lea": "25"}


def _ms_to_date(value):
    if value is None:
        return None
    return (EPOCH + dt.timedelta(milliseconds=value)).strftime("%Y-%m-%d")


def build_facilities(counties):
    current = read_js(os.path.join(DATA, "facilities.js"))
    old_codes = {f["properties"]["id"]: f["properties"].get("status_code")
                 for f in current["features"]}
    boxes = county_bboxes(counties)
    env = (min(b[0] for b in boxes.values()), min(b[1] for b in boxes.values()),
           max(b[2] for b in boxes.values()), max(b[3] for b in boxes.values()))
    features = geojson_pull(FACILITIES_URL, "1=1",
                            "id,name,type,status,ogrid,ogrid_name,district,ulstr,"
                            "latitude,longitude,effective_date,last_edited_on", env)
    out = []
    for feature in features:
        a = feature["properties"]
        if a.get("latitude") is None or a.get("longitude") is None:
            continue
        county = point_county(a["longitude"], a["latitude"], counties)
        if county is None:
            continue
        lon, lat = round(a["longitude"], 6), round(a["latitude"], 6)
        match = re.search(r"\(([A-Za-z0-9]+)\)\s*$", a.get("type") or "")
        props = {
            "id": a["id"], "name": a["name"],
            "type_code": match.group(1) if match else None,
            "type": a["type"],
            # status_code is an OCD workflow code the GIS service does not
            # publish; carry it over by facility id, null for new facilities.
            "status_code": old_codes.get(a["id"]),
            "status": a["status"],
            "ogrid": str(a["ogrid"]) if a.get("ogrid") is not None else None,
            "ogrid_name": a["ogrid_name"],
            "district_code": DISTRICT_CODES.get(a.get("district")),
            "district": a["district"],
            "county_code": COUNTY_CODES[county], "county": county,
            "ulstr": a["ulstr"], "latitude": lat, "longitude": lon,
            "effective_date": _ms_to_date(a.get("effective_date")),
            "last_edited_on": _ms_to_date(a.get("last_edited_on")),
        }
        out.append({"type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [lon, lat]},
                    "properties": props})
    check_drift(len(out), len(current["features"]), "facilities")
    if len(out) < 5000:
        raise Invalid(f"facilities: only {len(out)} records in Lea/Eddy")
    content = ("window.NM_FACILITIES=" + json.dumps(
        {"type": "FeatureCollection", "features": out}, separators=(",", ":"))
        + ";\n").encode("utf-8")
    return content, len(out), {}


# ----- state leases: NM SLO FeatureServer -> state-leases/slo-*.js -----

def build_slo(counties):
    boxes = county_bboxes(counties)
    env = (min(b[0] for b in boxes.values()), min(b[1] for b in boxes.values()),
           max(b[2] for b in boxes.values()), max(b[3] for b in boxes.values()))
    features = geojson_pull(SLO_URL, "1=1",
                            "UNIQUEKEY,STATUS,LSE_ACRG,VEREFF_DTE,VERTRM_DTE,"
                            "OGRID_CDE,OGRID_NAM", env)
    kept = []
    for feature in features:
        geom = feature.get("geometry")
        if not geom:
            continue
        if not any(geom_intersects_county(geom, counties[name]) for name in ("Lea", "Eddy")):
            continue
        props = feature["properties"]
        for key in ("VEREFF_DTE", "VERTRM_DTE"):
            if isinstance(props.get(key), (int, float)):
                props[key] = (EPOCH + dt.timedelta(milliseconds=props[key])
                              ).strftime("%Y-%m-%dT%H:%M:%S")
        kept.append(feature)
    current = read_js(os.path.join(BUILD_ROOT, "state-leases",
                                   "slo-oil-gas-leases-lea-eddy.js"))
    check_drift(len(kept), len(current["features"]), "state_leases")
    os.makedirs(STAGING, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d")
    staged = os.path.join(STAGING, f"slo-live-{stamp}.geojson")
    with open(staged, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"type": "FeatureCollection", "features": kept}, f)
    out_js = os.path.join(STAGING, "slo-out.js")
    converter = os.path.join(BUILD_ROOT, "Leases-QA", "make_state_leases.py")
    run = subprocess.run([sys.executable, converter, staged, out_js],
                         capture_output=True, text=True, timeout=1200)
    if run.returncode != 0:
        raise RuntimeError(f"SLO converter failed: {run.stderr.strip()[:200]}")
    data = read_js(out_js)
    statewide = arcgis_count(SLO_URL, "1=1")
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    data["provenance"]["obtained"] = (
        f"ArcGIS Feature Service live query on {today} "
        f"(statewide service count {statewide:,})")
    data["provenance"]["service"] = SLO_URL
    content = ("/* NM SLO active oil & gas leases, Lea + Eddy (generated by "
               "Leases-QA/make_state_leases.py). */\nwindow.NM_STATE_LEASES="
               + json.dumps(data, separators=(",", ":")) + ";\n").encode("utf-8")
    return content, len(data["features"]), {}


# ----- surface ownership: BLM SMA MapServer -> surface-ownership/blm-sma-*.js -----

def build_sma(counties):
    boxes = county_bboxes(counties)
    os.makedirs(STAGING, exist_ok=True)
    staged_paths = []
    for name in ("Lea", "Eddy"):
        # The cached SMA service fails (HTTP 500) on full-resolution geometry
        # for its giant dissolved polygons; ids-by-envelope works, and a
        # per-feature fetch generalized at 0.0005 deg works - the build's own
        # converter Douglas-Peucker simplifies at that same tolerance.
        ids = arcgis(SMA_URL + "/query",
                     {"where": "1=1", "geometry": ",".join(str(v) for v in boxes[name]),
                      "geometryType": "esriGeometryEnvelope",
                      "spatialRel": "esriSpatialRelIntersects", "inSR": 4326,
                      "returnIdsOnly": "true", "f": "json"}).get("objectIds") or []
        features = []
        for oid in ids:
            part = arcgis(SMA_URL + "/query",
                          {"where": f"OBJECTID={oid}",
                           "outFields": "ADMIN_AGENCY_CODE,ADMIN_UNIT_NAME,ADMIN_DEPT_CODE",
                           "returnGeometry": "true", "outSR": 4326,
                           "maxAllowableOffset": "0.0005", "f": "json"})
            for feature in part.get("features") or []:
                rings = (feature.get("geometry") or {}).get("rings") or []
                if rings:
                    features.append({
                        "type": "Feature", "properties": feature["attributes"],
                        "geometry": {"type": "Polygon", "coordinates": rings}})
        if not features:
            raise Invalid(f"surface_ownership: no SMA features returned for {name}")
        path = os.path.join(STAGING, f"sma-{name.lower()}.geojson")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"type": "FeatureCollection", "features": features}, f)
        staged_paths.append(path)
    out_js = os.path.join(STAGING, "sma-out.js")
    stats = os.path.join(STAGING, "sma-stats.json")
    converter = os.path.join(BUILD_ROOT, "Addendum-QA", "make_sma_layer.py")
    run = subprocess.run([sys.executable, converter, staged_paths[0], staged_paths[1],
                          os.path.join(DATA, "counties.js"), out_js, stats],
                         capture_output=True, text=True, timeout=1800)
    if run.returncode != 0:
        raise RuntimeError(f"SMA converter failed: {run.stderr.strip()[:200]}")
    data = read_js(out_js)
    if len(data.get("features") or []) < 5:
        raise Invalid("surface_ownership: converter produced too few agency features")
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    data["provenance"]["pulled"] = today
    data["provenance"]["source_files"] = [
        f"BLM_Natl_SMA_Cached_without_PriUnk MapServer layer 1, live query {today} "
        "(Lea and Eddy envelopes)"]
    content = ("window.NM_SURFACE_OWNERSHIP=" + json.dumps(data, separators=(",", ":"))
               + ";\n").encode("utf-8")
    return content, len(data["features"]), {}


# ----- OSE diversions: OSE Points of Diversion FS -> OSE-Overlay-QA/ose-layer.js -----

def _dump_label(epoch_ms):
    moment = EPOCH + dt.timedelta(milliseconds=epoch_ms)
    return moment.strftime("%B ") + str(moment.day) + moment.strftime(", %Y")


def _dump_stamp(epoch_ms):
    moment = EPOCH + dt.timedelta(milliseconds=epoch_ms)
    hour = moment.hour % 12 or 12
    ampm = "AM" if moment.hour < 12 else "PM"
    return (f"{moment.month}/{moment.day}/{moment.year} "
            f"{hour}:{moment.minute:02d}:{moment.second:02d} {ampm}")


def build_ose(counties):
    where = "county IN ('LE','ED')"
    fields = ("FID,pod_file,pod_rec_nb,county,use_of_wel,pod_status,datum,utm_zone,"
              "easting,northing,xy_source,xy_accurac,utm_accura,dump_date")
    expected = arcgis_count(OSE_URL, where)
    records, offset = [], 0
    dumps = {}
    while offset < expected:
        part = arcgis(OSE_URL + "/query",
                      {"where": where, "outFields": fields, "returnGeometry": "true",
                       "outSR": 4326, "orderByFields": "FID ASC",
                       "resultOffset": offset, "resultRecordCount": 2000, "f": "json"})
        batch = part.get("features") or []
        if not batch:
            break
        for feature in batch:
            a, g = feature["attributes"], feature.get("geometry") or {}
            if g.get("x") is None:
                continue
            dumps[a["dump_date"]] = dumps.get(a["dump_date"], 0) + 1
            county_name = {"ED": "Eddy", "LE": "Lea"}.get(a["county"])
            if county_name is None:
                continue
            geometry_county = point_county(g["x"], g["y"], counties)
            if geometry_county != county_name:
                continue        # original filter: record and geometry must agree
            records.append({
                "objectid": str(a["FID"]), "pod_file": a["pod_file"],
                "pod_rec_nb": str(a["pod_rec_nb"]),
                "county_record": county_name.upper(),
                "county_geometry": county_name.upper(),
                "use_of_wel": a["use_of_wel"], "pod_status": a["pod_status"],
                "datum": a["datum"],
                "utm_zone": int(a["utm_zone"]) if a.get("utm_zone") else None,
                "easting": float(a["easting"]) if a.get("easting") is not None else None,
                "northing": float(a["northing"]) if a.get("northing") is not None else None,
                "xy_source": a["xy_source"], "xy_accuracy": a["xy_accurac"],
                "utm_accuracy": a["utm_accura"],
                "dump_date": _dump_stamp(a["dump_date"]),
                "longitude_nad83": round(g["x"], 8), "latitude_nad83": round(g["y"], 8),
            })
        offset += len(batch)
    if offset < expected:
        raise Invalid(f"ose: pulled {offset} of {expected} source records")
    current = read_js(os.path.join(BUILD_ROOT, "OSE-Overlay-QA", "ose-layer.js"))
    check_drift(len(records), len(current), "ose")
    records.sort(key=lambda r: int(r["objectid"]))
    content = ("window.OSE_LOCAL=" + json.dumps(records, separators=(",", ":"))
               + ";\n").encode("utf-8")
    mode_dump = max(dumps, key=dumps.get) if dumps else None
    kept_by = {"EDDY": 0, "LEA": 0}
    for record in records:
        kept_by[record["county_geometry"]] += 1
    meta = {"dump_label": _dump_label(mode_dump) if mode_dump else None,
            "dump_stamp": _dump_stamp(mode_dump) if mode_dump else None,
            "pulled": expected, "kept": len(records),
            "pulled_eddy": arcgis_count(OSE_URL, "county='ED'"),
            "pulled_lea": arcgis_count(OSE_URL, "county='LE'"),
            "kept_eddy": kept_by["EDDY"], "kept_lea": kept_by["LEA"],
            "statewide": arcgis_count(OSE_URL, "1=1")}
    return content, len(records), meta


def update_ose_labels(old_label, meta, stamp):
    """Point the OSE layer's on-page date labels and coverage.json at the
    new dump. Only exact replacements of the previous dump's label."""
    new_label = meta.get("dump_label")
    if not new_label:
        return
    for root in ALL_ROOTS:
        code_path = os.path.join(root, "OSE-Overlay-QA", "integrated-ose.js")
        if old_label and new_label != old_label and os.path.exists(code_path):
            text = read_bytes(code_path).decode("utf-8")
            if old_label in text:
                back_up(code_path, text.encode("utf-8"), stamp,
                        os.path.join(root, "update-data", "backup"))
                write_atomic(code_path, text.replace(old_label, new_label).encode("utf-8"))
                log(f"ose label updated in {code_path}")
        coverage_path = os.path.join(root, "OSE-Overlay-QA", "coverage.json")
        if os.path.exists(coverage_path):
            try:
                coverage = json.loads(read_bytes(coverage_path).decode("utf-8"))
                coverage["counts"] = {
                    "statewide_service_rows": meta["statewide"],
                    "EDDY_county_code_rows": meta["pulled_eddy"],
                    "EDDY_plotted": meta["kept_eddy"],
                    "LEA_county_code_rows": meta["pulled_lea"],
                    "LEA_plotted": meta["kept_lea"],
                    "LEA_outside_or_county_disagrees": meta["pulled_lea"] - meta["kept_lea"],
                    "EDDY_outside_or_county_disagrees": meta["pulled_eddy"] - meta["kept_eddy"],
                }
                coverage["snapshot_dump_dates"] = {meta["dump_stamp"]: meta["kept"]}
                coverage["source_csv"] = f"OSE Points of Diversion FeatureServer live query {now_iso()}"
                coverage["http"] = (f"FeatureServer query succeeded; {meta['kept']} records kept "
                                    f"of {meta['pulled']} county-tagged.")
                coverage["catalog_as_of"] = now_iso()[:10]
                write_atomic(coverage_path, (json.dumps(coverage, indent=1) + "\n").encode("utf-8"))
            except (ValueError, KeyError, OSError) as e:
                log(f"ose coverage update failed in {root}: {e}")


LAYER_JOBS = [
    ("facilities", "OCD GIS Facilities_Public",
     "data/facilities.js", build_facilities),
    ("state_leases", "NM SLO Active Oil and Gas Leases (ArcGIS FeatureServer)",
     "state-leases/slo-oil-gas-leases-lea-eddy.js", build_slo),
    ("surface_ownership", "BLM Surface Management Agency (BLM Natl SMA MapServer)",
     "surface-ownership/blm-sma-lea-eddy.js", build_sma),
    ("ose", "OSE Points of Diversion (ArcGIS FeatureServer)",
     "OSE-Overlay-QA/ose-layer.js", build_ose),
]


def refresh_layers(counties, stamp):
    """Run every added layer; returns {key: (ok, count, meta)}."""
    results = {}
    for key, _source, rel_path, builder in LAYER_JOBS:
        try:
            content, count, meta = builder(counties)
            written = install_file(rel_path, content, stamp)
            results[key] = (True, count, meta)
            log(f"{key} ok count={count} files={'written' if written else 'unchanged'}")
            say(f"{key} ok count={count}")
        except Exception as e:
            reason = " ".join(str(e).split())[:160] or type(e).__name__
            results[key] = (False, None, {})
            log(f"{key} error: {reason}")
            say(f"{key} error: {reason}")
    return results


def write_status(result, count=None, layer_results=None):
    try:
        previous_all = read_js(STATUS)
    except (OSError, ValueError, KeyError, TypeError):
        previous_all = {}
    previous = previous_all.get("wells") or {}
    now = now_iso()
    ok = result == "ok"
    status = {
        "generated_at": now,
        "wells": {
            "source": "OCD GIS Wells_Public",
            "last_success": now if ok else previous.get("last_success"),
            "count": count if ok else previous.get("count"),
            "bundled_asof": "2026-12-19",
        },
        "last_attempt": now,
        "last_result": result,
        "production": {"asof": "through Oct 2026 - GO-TECH pull Dec 19, 2026",
                       "auto": False},
    }
    for key, source, _rel, _builder in LAYER_JOBS:
        prev_entry = previous_all.get(key) or {}
        entry = {"source": source, "auto": True,
                 "last_success": prev_entry.get("last_success"),
                 "count": prev_entry.get("count")}
        outcome = (layer_results or {}).get(key)
        if outcome and outcome[0]:
            entry["last_success"] = now
            entry["count"] = outcome[1]
            entry.pop("last_error", None)
        elif outcome:
            entry["last_error"] = now
        status[key] = entry
    content = ("window.NM_DATA_STATUS=" + json.dumps(status, indent=1)
               + ";\n").encode("utf-8")
    install_status(content)


def log(text):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{now_iso()} {text}\n")


def acquire_lock():
    for _ in range(2):
        try:
            handle = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(handle, str(os.getpid()).encode())
            os.close(handle)
            return True
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(LOCK) < LOCK_STALE:
                    return False
                os.remove(LOCK)
            except FileNotFoundError:
                pass
    return False


# ---------- run ----------

def refresh(url, dry_run):
    """Returns (row count, summary text)."""
    current = read_js(WELLS)
    features = pull(url)
    rows = dedupe([to_row(f) for f in features])
    validate(rows, len(current))
    old = {row[2]: row for row in reversed(current)}    # first occurrence wins
    new = {row[2]: row for row in rows}
    changed = sum(1 for api in new.keys() & old.keys() if new[api] != old[api])
    summary = (f"pulled={len(features)} rows_before={len(current)} "
               f"rows_after={len(rows)} added={len(new.keys() - old.keys())} "
               f"removed={len(old.keys() - new.keys())} changed={changed} "
               f"duplicates_dropped={len(features) - len(rows)}")
    wells, counts = wells_bytes(rows), counts_bytes(rows)
    if dry_run:
        return len(rows), summary + " files=dry-run"
    written = install(wells, counts)
    return len(rows), summary + (" files=written" if written else " files=unchanged")


def main():
    parser = argparse.ArgumentParser(description="Refresh Lea/Eddy well data.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--url", default=URL)
    args = parser.parse_args()

    if not args.dry_run and not acquire_lock():
        log("skipped: another refresh is running")
        say("skipped: another refresh is running")
        return 0
    try:
        count = None
        try:
            count, detail = refresh(args.url, args.dry_run)
            result, code = "ok", 0
        except Offline as e:
            result, detail, code = "offline", str(e), 2
        except Invalid as e:
            result, detail, code = f"error: validation - {e}", "", 3
        except Exception as e:
            reason = " ".join(str(e).split())[:160] or type(e).__name__
            result, detail, code = f"error: {reason}", type(e).__name__, 4
        layer_results = None
        if not args.dry_run and result != "offline":
            stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            old_ose_label = None
            try:
                ose_records = read_js(os.path.join(
                    BUILD_ROOT, "OSE-Overlay-QA", "ose-layer.js"))
                moment = dt.datetime.strptime(ose_records[0]["dump_date"],
                                              "%m/%d/%Y %I:%M:%S %p")
                old_ose_label = (moment.strftime("%B ") + str(moment.day)
                                 + moment.strftime(", %Y"))
            except Exception:
                pass
            try:
                layer_results = refresh_layers(load_counties(), stamp)
            except Exception as e:
                log(f"layer refresh aborted: {e}")
            if layer_results and layer_results.get("ose", (False,))[0]:
                update_ose_labels(old_ose_label, layer_results["ose"][2], stamp)
        if not args.dry_run and result != "offline":
            try:
                import refresh_onrr_assoc
                refresh_onrr_assoc.refresh_onrr(ALL_ROOTS, log, dry_run=False)
            except Exception as e:
                log("onrr kept last good file: " + (" ".join(str(e).split())[:180] or type(e).__name__))
        if not args.dry_run:
            try:
                import refresh_holding
                refresh_holding.refresh_holding(ALL_ROOTS, log)
            except Exception as e:
                log("holding kept last good file: " + (" ".join(str(e).split())[:180] or type(e).__name__))
            try:
                import refresh_ocd_standing
                refresh_ocd_standing.refresh_ocd_standing(ALL_ROOTS, log)
            except Exception as e:
                log("OCD standing kept last good file · " + (" ".join(str(e).split())[:180] or type(e).__name__))
            write_status(result, count, layer_results)
            log(f"{result} {detail}".rstrip())
        say(f"{result} {detail}".rstrip())
        return code
    finally:
        if not args.dry_run:
            os.remove(LOCK)


if __name__ == "__main__":
    sys.exit(main())

