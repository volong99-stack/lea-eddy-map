"""Download ONRR association sources and rebuild data/onrr-holding.js.

Reuses the join in the original ONRR extractor and the
holding-file builder from the Dec 29 ONRR association build.
The live file is replaced only when the rebuild succeeds and the row
count is sane. Otherwise the last good file stays and the reason is logged.
"""
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "onrr-refresh")
BASE = "https://onrr-frontend.app.cloud.gov/document/"
LISTS = "https://onrr-frontend.app.cloud.gov/references/reference-lists"
SOURCES = ("XREF.txt", "ALwState.xlsx", "saaname.xlsx")
BASELINE_ROWS = 10931
MIN_ROWS = 5000
MIN_FRACTION = 0.50
NODE_CANDIDATES = []


def find_node():
    for path in NODE_CANDIDATES:
        if os.path.isfile(path):
            return path
    found = shutil.which("node")
    if found:
        return found
    raise RuntimeError("node.exe not found for the ONRR extract join")


def download(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; map-data-refresh/1.0)"})
    with urllib.request.urlopen(req, timeout=120) as response:
        body = response.read()
    if not body:
        raise RuntimeError("empty download: " + url)
    tmp = dest + ".tmp"
    with open(tmp, "wb") as f:
        f.write(body)
    os.replace(tmp, dest)
    return len(body)


def xref_vintage():
    req = urllib.request.Request(LISTS, headers={"User-Agent": "Mozilla/5.0 (compatible; map-data-refresh/1.0)"})
    with urllib.request.urlopen(req, timeout=90) as response:
        html = response.read().decode("utf-8", "replace")
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text)
    m = re.search(r"Cross-Reference\s+Updated\s+(\d{2}/\d{2}/\d{4})", text)
    if not m:
        return None
    return m.group(1)


def count_csv_rows(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return max(sum(1 for _ in f) - 1, 0)


def previous_rows(live_path, sidecar):
    if os.path.isfile(sidecar):
        try:
            meta = json.loads(open(sidecar, encoding="utf-8").read())
            if isinstance(meta.get("rows"), int) and meta["rows"] > 0:
                return meta["rows"]
        except Exception:
            pass
    return BASELINE_ROWS


def sane(rows, previous):
    if rows <= 0:
        return False, "empty result"
    if rows < MIN_ROWS:
        return False, "near-empty result (%d rows, floor %d)" % (rows, MIN_ROWS)
    basis = previous if previous else BASELINE_ROWS
    if rows < MIN_FRACTION * basis:
        return False, "near-empty result (%d rows, below half of %d)" % (rows, basis)
    return True, ""


def materialize_builder(work, map_root, extract):
    os.makedirs(work, exist_ok=True)
    for name in ("explore.py", "explore3.py", "explore4.py", "formations.py", "builddata.py"):
        text = open(os.path.join(LIB, name), encoding="utf-8").read()
        text = text.replace("__MAP_ROOT__", map_root).replace("__WORK__", work).replace("__EXTRACT__", extract)
        with open(os.path.join(work, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)


def add_vintage(holding_path, vintage, vintage_kind, refreshed_at, rows, extract_sha):
    raw = open(holding_path, encoding="utf-8").read()
    prefix = "window.NM_ONRR_HOLDING="
    if not raw.startswith(prefix):
        raise RuntimeError("holding file does not start with window.NM_ONRR_HOLDING=")
    payload = raw[len(prefix):].strip()
    if payload.endswith(";"):
        payload = payload[:-1]
    data = json.loads(payload)
    data["xrefUpdated"] = vintage
    data["xrefUpdatedSource"] = vintage_kind
    data["refreshedAt"] = refreshed_at
    data["extractRows"] = rows
    data["extractSha256"] = extract_sha
    out = prefix + json.dumps(data, ensure_ascii=True, separators=(",", ":")) + ";\n"
    with open(holding_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(out)
    return data


def refresh_onrr(roots, log, dry_run=False):
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    refreshed_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    work = os.path.join(HERE, "staging", "onrr-" + stamp)
    src = os.path.join(work, "src")
    os.makedirs(src, exist_ok=True)
    try:
        sizes = {}
        for name in SOURCES:
            sizes[name] = download(BASE + name, os.path.join(src, name))
        vintage = None
        vintage_kind = "refresh date"
        try:
            vintage = xref_vintage()
        except Exception as e:
            log("onrr vintage page failed: " + " ".join(str(e).split())[:160])
        if vintage:
            vintage_kind = "XREF file update date on the ONRR reference lists page"
        else:
            vintage = dt.datetime.now().strftime("%m/%d/%Y")
            vintage_kind = "refresh date"

        extract = os.path.join(work, "onrr-association-extract.csv")
        map_root = None
        for root in roots:
            if os.path.isdir(os.path.join(root, "data")):
                map_root = root
                break
        if not map_root:
            raise RuntimeError("no map data folder found")
        node = find_node()
        proc = subprocess.run(
            [sys.executable, os.path.join(LIB, "stdlib_extract.py"), src, os.path.join(map_root, "data"), extract, node],
            capture_output=True, text=True,
        )
        if proc.returncode != 0 or not os.path.isfile(extract):
            raise RuntimeError("extract failed: " + ((proc.stderr or proc.stdout or "")[-300:]))
        rows = count_csv_rows(extract)
        extract_sha = hashlib.sha256(open(extract, "rb").read()).hexdigest().upper()

        live = os.path.join(map_root, "data", "onrr-holding.js")
        sidecar = os.path.join(HERE, "onrr-assoc-status.json")
        prev = previous_rows(live, sidecar)
        ok, why = sane(rows, prev)
        if not ok:
            log("onrr kept last good file: " + why)
            return "kept last good: " + why

        builder = os.path.join(work, "builder")
        materialize_builder(builder, map_root, extract)
        built = subprocess.run(
            [sys.executable, os.path.join(builder, "builddata.py")],
            cwd=builder, capture_output=True, text=True,
        )
        holding = os.path.join(builder, "onrr-holding.js")
        if built.returncode != 0 or not os.path.isfile(holding):
            raise RuntimeError("holding rebuild failed: " + ((built.stderr or built.stdout or "")[-300:]))
        add_vintage(holding, vintage, vintage_kind, refreshed_at + " local", rows, extract_sha)
        content = open(holding, "rb").read()
        if len(content) < 100000:
            log("onrr kept last good file: holding file near-empty (%d bytes)" % len(content))
            return "kept last good: holding file near-empty"

        if dry_run:
            log("onrr dry-run rows=%d vintage=%s (%s) bytes=%d" % (rows, vintage, vintage_kind, len(content)))
            return "dry-run rows=%d" % rows

        written = []
        for root in roots:
            data_dir = os.path.join(root, "data")
            if not os.path.isdir(data_dir):
                log("onrr install skipped (not present): " + data_dir)
                continue
            dest = os.path.join(data_dir, "onrr-holding.js")
            old = open(dest, "rb").read() if os.path.isfile(dest) else None
            if old == content:
                written.append(root + " unchanged")
                continue
            if old is not None:
                backup_dir = os.path.join(root, "update-data", "backup")
                os.makedirs(backup_dir, exist_ok=True)
                with open(os.path.join(backup_dir, "onrr-holding-" + stamp + ".js"), "wb") as f:
                    f.write(old)
            tmp = dest + ".tmp"
            with open(tmp, "wb") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, dest)
            written.append(root + " written")
        meta = {
            "rows": rows,
            "extractSha256": extract_sha,
            "xrefUpdated": vintage,
            "xrefUpdatedSource": vintage_kind,
            "refreshedAt": refreshed_at,
            "bytes": len(content),
            "downloads": sizes,
        }
        with open(sidecar, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2)
        log("onrr ok rows=%d vintage=%s (%s) %s" % (rows, vintage, vintage_kind, "; ".join(written)))
        return "ok rows=%d vintage=%s" % (rows, vintage)
    except Exception as e:
        reason = " ".join(str(e).split())[:220] or type(e).__name__
        log("onrr kept last good file: " + reason)
        return "kept last good: " + reason


if __name__ == "__main__":
    roots = sys.argv[1:]
    def log(text):
        print(text)
    print(refresh_onrr(roots, log, dry_run=os.environ.get("ONRR_DRY_RUN") == "1"))
