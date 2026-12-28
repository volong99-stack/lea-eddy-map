"""Refresh the map's well layer from the OCD GIS Wells_Public service.

Replaces data/wells-points.js and data/status-counts.js with the source's
current publication for Lea and Eddy counties, and records the outcome in
update-data/data-status.js for the sidebar freshness line. The same three
files are mirrored to every map copy listed in MIRROR_ROOTS (the Desktop
package Long opens), so all copies stay identical after each run.

Usage: refresh-hub-data.py [--dry-run] [--url LAYER_URL]
Exit:  0 success (or another run holds the lock), 2 offline,
       3 validation failed, 4 any other error.
Data files are only written on exit 0. --dry-run writes no file at all.
"""
import argparse
import datetime as dt
import http.client
import json
import os
import re
import socket
import ssl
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


def write_status(result, count=None):
    try:
        previous = read_js(STATUS)["wells"]
    except (OSError, ValueError, KeyError, TypeError):
        previous = {}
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
        "production": None,
        "facilities": None,
    }
    content = ("window.NM_DATA_STATUS=" + json.dumps(status, indent=1)
               + ";\n").encode("utf-8")
    write_atomic(STATUS, content)
    for root in MIRROR_ROOTS:
        mirror_status = os.path.join(root, "update-data", "data-status.js")
        if not os.path.isdir(os.path.dirname(mirror_status)):
            continue
        try:
            write_atomic(mirror_status, content)
        except OSError:
            log(f"mirror status write failed: {root}")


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
        if not args.dry_run:
            write_status(result, count)
            log(f"{result} {detail}".rstrip())
        say(f"{result} {detail}".rstrip())
        return code
    finally:
        if not args.dry_run:
            os.remove(LOCK)


if __name__ == "__main__":
    sys.exit(main())



