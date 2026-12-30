"""Rebuild data/holding-accuracy.js from OCD's newest production and completion files.

Runs at the end of refresh-hub-data.py (every 6 hours and at logon), next to the ONRR association refresh and
in the same way: the live file is replaced only when the rebuild succeeds and passes its checks. Otherwise the
last good file stays, and the reason goes to the log and to the map's panel.

Files written in each map copy that has the holding panel (no-capable-well.js):
  data/holding-accuracy.js            the facts the panel uses, with their as-of dates inside
  data/holding-accuracy-last-good.js  the version before the current one; the panel uses it if the first cannot load
  data/holding-refresh-status.js      when OCD was last checked and how that went
  update-data/holding-last-change.csv every case whose result changed at the last data change

usage: refresh_holding.py <map root> [<map root> ...]
"""
import csv
import datetime as dt
import glob
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "holding-refresh")
CACHE = os.environ.get("OCD_CACHE") or os.path.join(HERE, "staging", "ocd-cache")
PANEL = "no-capable-well.js"
LIVE, LAST_GOOD, STATUS = "holding-accuracy.js", "holding-accuracy-last-good.js", "holding-refresh-status.js"
MAX_DROP, MAX_RISE = 0.10, 0.25       # allowed change in producing / open completions between two builds
MAX_LIST_CHANGE = 0.25                # allowed change in the listed counts

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
sys.path.insert(0, LIB)


class Held(Exception):
    """The rebuild ran but looks wrong, so it is not installed."""


def now_iso():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def short(e):
    return " ".join(str(e).split())[:220] or type(e).__name__


def write_atomic(path, content):
    if os.path.isfile(path):
        if open(path,"rb").read()==content:
            return
        backup = path + ".bak-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-ocd"
        shutil.copy2(path,backup)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(10):         # the map server may have the file open for a moment
        try:
            return os.replace(tmp, path)
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(1)


def newest_extract():
    """The ONRR extract from the latest good ONRR refresh; else the copy shipped with this code."""
    found = sorted(glob.glob(os.path.join(HERE, "staging", "onrr-*", "onrr-association-extract.csv")), reverse=True)
    for path in found + [os.path.join(LIB, "onrr-association-extract.csv")]:
        with open(path, encoding="utf-8-sig", newline="") as f:
            if sum(1 for _ in f) > 5000:
                return path
    raise RuntimeError("no usable ONRR extract")


def read_status(root):
    try:
        with open(os.path.join(root, "data", STATUS), encoding="utf-8") as f:
            return json.loads(f.read().split("=", 1)[1].rstrip().rstrip(";"))
    except (OSError, ValueError, IndexError):
        return {}


def write_status(roots, ok, message, data_id=None):
    now = now_iso()
    for root in roots:
        old = read_status(root)
        status = {"checkedAt": now, "ok": ok, "message": message,
                  "lastGoodCheck": now if ok else old.get("lastGoodCheck"), "dataId": data_id or old.get("dataId")}
        write_atomic(os.path.join(root, "data", STATUS), ("window.NM_HOLDING_REFRESH=" + json.dumps(status) + ";\n").encode("ascii"))


def results(node, root, path, work, name):
    out = os.path.join(work, name + ".json")
    p = subprocess.run([node, "--max-old-space-size=6144", os.path.join(LIB, "check_build.js"), root, path, out],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900, creationflags=NO_WINDOW)
    if p.returncode or not os.path.isfile(out):
        raise Held("the map's own code cannot use the rebuilt data: " + short((p.stderr or p.stdout)[-300:]))
    with open(out, encoding="utf-8") as f:
        return json.load(f)


def size_of(data):
    w = data["wells"].values()
    return {"producing completions": sum(len(x.get("p", [])) for x in w), "active completions": sum(len(x.get("a", [])) for x in w)}


def check(new, old, new_results, old_results):
    """Raise Held if the rebuild looks broken. old may be None when no good file is installed."""
    if not new["wells"] or not new_results["cases"]:
        raise Held("the rebuild is empty")
    if not new_results["buttons"]["leases"]["listed"] or not new_results["buttons"]["cas"]["listed"]:
        raise Held("the rebuild lists no leases or no CAs")
    if old is None:
        return
    a, b = size_of(old), size_of(new)
    for k in a:
        if b[k] < a[k] * (1 - MAX_DROP) or b[k] > a[k] * (1 + MAX_RISE):
            raise Held("%s went from %d to %d" % (k, a[k], b[k]))
    was, now = old.get("asOf") or {}, new["asOf"]
    for k in ("productionThrough", "productionFile", "completionFile"):
        if now[k] < was.get(k, ""):
            raise Held("OCD's %s went backwards, from %s to %s" % (k, was[k], now[k]))
    if set(new_results["cases"]) != set(old_results["cases"]):
        raise Held("the case roster changed from %d to %d" % (len(old_results["cases"]), len(new_results["cases"])))
    for k in ("leases", "cas"):
        x, y = old_results["buttons"][k]["listed"], new_results["buttons"][k]["listed"]
        if abs(y - x) > max(25, MAX_LIST_CHANGE * x):
            raise Held("listed %s went from %d to %d" % (k, x, y))


def moved_cases(old, new):
    o, n = old["cases"], new["cases"]
    return [(s, n[s]["k"], n[s]["name"], o[s]["r"], n[s]["r"]) for s in sorted(n) if s in o and o[s]["r"] != n[s]["r"]]


def install(root, content, stamp):
    data = os.path.join(root, "data")
    live = os.path.join(data, LIVE)
    if os.path.isfile(live):
        import build_holding
        with open(live, "rb") as f:
            before = f.read()
        try:
            if build_holding.read(live).get("asOf"):
                write_atomic(os.path.join(data, LAST_GOOD), before)
        except ValueError:
            pass                      # a damaged file never becomes the fallback
    write_atomic(live, content)


def refresh_holding(roots, log):
    """Returns a one-line outcome. Never raises for a failed refresh; the last good data stays."""
    targets = [r for r in roots if os.path.isfile(os.path.join(r, PANEL)) and os.path.isdir(os.path.join(r, "data"))]
    if not targets:
        log("holding skipped: no map copy here has the holding panel")
        return "skipped"
    work = tempfile.mkdtemp(prefix="holding-")
    try:
        import build_holding
        import ocd_facts
        import refresh_onrr_assoc
        node = refresh_onrr_assoc.find_node()
        base = targets[0]
        cache = CACHE if os.path.isdir(os.path.splitdrive(CACHE)[0] + "\\") else os.path.join(HERE, "staging", "ocd-cache")
        with open(os.path.join(LIB, "static-facts.json"), encoding="utf-8") as f:
            static = json.load(f)
        facts = ocd_facts.get_facts(cache, static["producingSince"], log)
        if not all(facts[k] for k in ("production","pools","completions")):
            raise Held("incomplete OCD response")
        new = build_holding.build(base, facts, newest_extract(), static)

        old, old_path = None, None
        for name in (LIVE, LAST_GOOD):
            path = os.path.join(base, "data", name)
            try:
                old, old_path = build_holding.read(path), path
                break
            except (OSError, ValueError):
                log("holding note: %s is missing or damaged" % path)
        content = build_holding.text_of(new).encode("ascii")
        about = "production through %s, OCD file dated %s" % (new["asOf"]["productionThrough"], new["asOf"]["productionFile"])
        if not new.get("unitHits") or not new.get("wells") or not new.get("pools"):
            raise Held("incomplete rebuild")
        if old and any(old.get(k)!=new.get(k) for k in ("pending","bigEddyUnit","setAside","producingSince")):
            raise Held("owner settings changed")
        for root in targets[1:]:
            for key in (LIVE,LAST_GOOD):
                try:
                    other = build_holding.read(os.path.join(root,"data",key))
                except (OSError,ValueError):
                    continue
                if any(other.get("asOf",{}).get(k,"") > new["asOf"][k] for k in ("productionThrough","productionFile","completionFile")):
                    raise Held("OCD dates behind mirror")
                if other.get("dataId") not in ((old or {}).get("dataId"),new["dataId"]):
                    raise Held("mirror needs separate validation")
                break
        moved = []
        if old is None or old.get("dataId") != new["dataId"]:
            candidate = os.path.join(work, LIVE)
            with open(candidate, "wb") as f:
                f.write(content)
            new_results = results(node, base, candidate, work, "new")
            old_results = results(node, base, old_path, work, "old") if old else None
            check(new, old, new_results, old_results)
            if old_results:
                moved = moved_cases(old_results, new_results)
            count = {k: v["listed"] for k, v in new_results["buttons"].items()}
            about += "; listed leases %d, CAs %d; %d cases changed" % (count["leases"], count["cas"], len(moved))
        stamp, written = dt.datetime.now().strftime("%Y%m%d-%H%M%S"), []
        for root in targets:
            live = os.path.join(root, "data", LIVE)
            same = os.path.isfile(live) and open(live, "rb").read() == content
            if not same:
                install(root, content, stamp)
                text = io.StringIO()
                w = csv.writer(text, lineterminator="\r\n")
                w.writerow(["serial", "type", "name", "result before", "result now"])
                w.writerows(moved)
                os.makedirs(os.path.join(root, "update-data"),exist_ok=True)
                write_atomic(os.path.join(root, "update-data", "holding-last-change.csv"), text.getvalue().encode("utf-8-sig"))
            try:
                build_holding.read(os.path.join(root, "data", LAST_GOOD))
            except (OSError, ValueError):
                write_atomic(os.path.join(root, "data", LAST_GOOD), content)
            written.append(root + (" unchanged" if same else " written"))
        write_status(targets, True, "ok", new["dataId"])
        log("holding ok %s; %s" % (about, "; ".join(written)))
        return "ok " + about
    except Exception as e:
        reason = short(e)
        log("holding kept last good file: " + reason)
        try:
            write_status(targets, False, reason)
        except OSError as e2:
            log("holding status write failed: " + short(e2))
        return "kept last good: " + reason
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    print(refresh_holding(sys.argv[1:], lambda text: print(now_iso(), text, flush=True)))
