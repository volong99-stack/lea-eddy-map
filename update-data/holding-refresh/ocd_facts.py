"""Get OCD's newest bulk files and pull out the Lea/Eddy facts the holding rules need.

Source: OCD's public FTP server (OCD Interface v1.1). Files are checked by size and time stamp and
downloaded only when they changed. The zips are read as a stream, so the 49 GB production XML is never
written to disk. Extracted facts are cached and shared by both refresh jobs.
"""
import collections
import datetime as dt
import ftplib
import gzip
import html
import json
import os
import queue
import re
import threading
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor

HOST = "164.64.106.6"
BASE = "/Public/OCD/OCD Interface v1.1/"
FILES = {
    "production": "volumes/wcproduction/wcproduction.zip",
    "completions": "core/wchistory/wchistory.zip",
    "pools": "core/pool/pool.zip",
}
FACTS_VERSION = 1
WORKERS = 5
MIN_BYTES = {"production": 300 << 20, "completions": 10 << 20, "pools": 50 << 10}
LOCK_STALE = 90 * 60
FIELD = re.compile(r"<(\w+)>([^<]*)</\1>")


class NotAvailable(Exception):
    """OCD's server could not be reached or did not give a complete file."""


# ---------- FTP ----------

def connect():
    ftp = ftplib.FTP(timeout=90)
    ftp.connect(HOST)
    ftp.login()
    ftp.voidcmd("TYPE I")
    return ftp


def listing():
    """{name: {size, stamp}}; stamp is the server's own file time, YYYYMMDDHHMMSS."""
    error = None
    for attempt in range(3):
        try:
            ftp = connect()
            try:
                out = {}
                for name, path in FILES.items():
                    out[name] = {"size": ftp.size(BASE + path),
                                 "stamp": ftp.voidcmd("MDTM " + BASE + path).split()[1][:14]}
                return out
            finally:
                ftp.close()
        except (OSError, EOFError, ftplib.Error) as e:
            error = e
            time.sleep(10 * (attempt + 1))
    raise NotAvailable("OCD's file server could not be reached (%s)" % " ".join(str(error).split())[:120])


def download(name, meta, dest):
    """Resumable download. The file must not change on the server while it is being read."""
    part = dest + ".part"
    if os.path.exists(part):
        os.remove(part)
    error = None
    for attempt in range(6):
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if have == meta["size"]:
            break
        try:
            ftp = connect()
            try:
                with open(part, "ab") as f:
                    ftp.retrbinary("RETR " + BASE + FILES[name], f.write, blocksize=1 << 20, rest=have or None)
            finally:
                ftp.close()
        except (OSError, EOFError, ftplib.Error) as e:
            error = e
            time.sleep(10)
    if not os.path.exists(part) or os.path.getsize(part) != meta["size"]:
        raise NotAvailable("%s download incomplete (%s)" % (name, " ".join(str(error).split())[:100]))
    if listing()[name] != meta:
        raise NotAvailable("OCD replaced the %s file during the download; the next run will get it" % name)
    os.replace(part, dest)


# ---------- reading ----------

def unzip(path, block=32 << 20):
    """Yield the zip's single XML file in blocks. Reading to the end makes zipfile check the CRC, so a damaged file raises instead of passing."""
    q = queue.Queue(4)
    stop = threading.Event()

    def put(item):
        while not stop.is_set():
            try:
                return q.put(item, timeout=1)
            except queue.Full:
                pass

    def pump():
        try:
            with zipfile.ZipFile(path) as z:
                names = [n for n in z.namelist() if n.lower().endswith(".xml")]
                if len(names) != 1:
                    raise ValueError("expected one XML file in " + os.path.basename(path))
                with z.open(names[0]) as f:
                    while not stop.is_set():
                        b = f.read(block)
                        if not b:
                            break
                        put(b)
            put(None)
        except Exception as e:
            put(e)

    threading.Thread(target=pump, daemon=True).start()
    try:
        while True:
            b = q.get()
            if isinstance(b, Exception):
                raise NotAvailable("damaged OCD file: " + str(b)[:120])
            if b is None:
                break
            yield b
    finally:
        stop.set()


def records(path, tag):
    """Yield the text of each <tag ...>...</tag> record."""
    end, start, seen = "</" + tag + ">", re.compile("<" + tag + r"[ >]"), 0
    for block in raw_blocks(path, tag):
        for rec in block.decode("utf-16-le", "replace").split(end)[:-1]:
            m = start.search(rec)
            if m:
                seen += 1
                yield rec[m.start():]
    if not seen:
        raise NotAvailable("no records found in the OCD %s file" % tag)


def clean(v):
    return html.unescape(v or "").strip()


def api_of(d):
    return "30" + d["api_cnty_cde"].strip().zfill(3) + d["api_well_idn"].strip().zfill(5)


def raw_blocks(path, tag):
    """Undecoded UTF-16 blocks that each end on a record boundary."""
    end, tail = ("</" + tag + ">").encode("utf-16-le"), b""
    for b in unzip(path):
        b = tail + b
        cut = b.rfind(end)
        if cut < 0:
            tail = b
            continue
        yield b[:cut + len(end)]
        tail = b[cut + len(end):]
    if "</".encode("utf-16-le") not in tail:
        raise NotAvailable("the OCD %s file is cut short" % tag)


def production_block(block, since):
    """Lea/Eddy oil and gas volumes in one block, from January of the first year on. Runs in a worker process."""
    high = block[1::2]
    text = block[::2].decode("latin-1") if high.count(0) == len(high) else block.decode("utf-16-le", "replace")
    year, best, n, end = int(since[:4]), {}, 0, "</wcproduction>"
    wanted = re.compile(r"<prodn_yr>(?:%s)</prodn_yr>" % "|".join(str(y) for y in range(year, year + 40)))
    for m in wanted.finditer(text):
        i, j = text.rfind("<wcproduction ", 0, m.start()), text.find(end, m.start())
        if i < 0 or j < 0:
            raise NotAvailable("unexpected layout in the OCD wcproduction file")
        rec, n = text[i:j], n + 1
        if "<api_cnty_cde>15<" not in rec and "<api_cnty_cde>25<" not in rec:
            continue
        d = dict(FIELD.findall(rec))
        if d["api_st_cde"].strip() != "30" or clean(d["prd_knd_cde"]) not in ("O", "G"):
            continue
        key = (api_of(d), d["pool_idn"].strip(), "%s-%02d" % (d["prodn_yr"].strip(), int(d["prodn_mth"])), clean(d["prd_knd_cde"]))
        v = (d["mod_dte"], d["eff_dte"], float(d.get("prod_amt") or 0))
        if key not in best or v[:2] > best[key][:2]:
            best[key] = v
    return n, best


def read_production(path, since):
    """Every Lea/Eddy completion with oil or gas in `since` (YYYY-MM) or later: {api: {pool: last month}}.
    The latest amended version of each month wins. Also returns completions reporting oil or gas per month."""
    best, seen, waiting = {}, 0, collections.deque()

    def take(job):
        nonlocal seen
        n, part = job.result()
        seen += n
        for key, v in part.items():
            if key not in best or v[:2] > best[key][:2]:
                best[key] = v

    # One thread unzips, worker processes search the blocks. At most WORKERS + 2 blocks are in memory.
    with ProcessPoolExecutor(WORKERS) as pool:
        for block in raw_blocks(path, "wcproduction"):
            waiting.append(pool.submit(production_block, block, since))
            if len(waiting) > WORKERS + 2:
                take(waiting.popleft())
        while waiting:
            take(waiting.popleft())
    if not best:
        raise NotAvailable("no records found in the OCD wcproduction file")
    months, last = collections.defaultdict(set), {}
    for (api, pool, month, _), v in best.items():
        if v[2] > 0:
            months[month].add((api, pool))
            if month >= since and month > last.setdefault(api, {}).get(pool, ""):
                last[api][pool] = month
    return {"producing": {a: p for a, p in last.items() if p},
            "months": {m: len(s) for m, s in sorted(months.items())},
            "newestRecord": max(v[0] for v in best.values())}


def read_completions(path):
    """Current (open) completion records: {api: [[pool, status code, spacing unit], ...]}."""
    out = collections.defaultdict(list)
    for rec in records(path, "wchistory"):
        if "<api_cnty_cde>15<" not in rec and "<api_cnty_cde>25<" not in rec:
            continue
        d = dict(FIELD.findall(rec))
        if d.get("api_st_cde", "").strip() != "30" or d.get("rec_termn_dte", "")[:4] != "9999":
            continue
        out[api_of(d)].append([d["pool_idn"].strip(), clean(d.get("wc_stat_cde")), d.get("spc_unit_idn", "").strip()])
    return dict(out)


def read_pools(path):
    out = {}
    for rec in records(path, "pool"):
        d = dict(FIELD.findall(rec))
        if d.get("pool_idn"):
            out[d["pool_idn"].strip()] = clean(d.get("pool_nam"))
    return out


def as_of_month(months):
    """Latest month that is mostly reported: at least half the peak producing completions in this window.
    The newest month in the file usually has only a handful of early reports."""
    names = sorted(months)
    for i in range(len(names) - 1, 0, -1):
        if months[names[i]] >= 0.5 * max(months.values()):
            return names[i]
    return names[0]


# ---------- cache ----------

class Lock:
    def __init__(self, path, wait):
        self.path, self.wait = path, wait

    def __enter__(self):
        until = time.time() + self.wait
        while True:
            try:
                h = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(h, str(os.getpid()).encode())
                os.close(h)
                return self
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.path) > LOCK_STALE:
                        os.remove(self.path)
                        continue
                except FileNotFoundError:
                    continue
                if time.time() > until:
                    raise NotAvailable("the other refresh job is still reading OCD's files")
                time.sleep(5)

    def __exit__(self, *_):
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass


def save_json(path, value):
    tmp = path + ".tmp"
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=5) as f:
        json.dump(value, f, separators=(",", ":"))
    os.replace(tmp, path)


def load_json(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)


def get_facts(cache, since, say, listed=None, wait=45 * 60):
    """Newest facts, from the cache when OCD's files have not changed."""
    os.makedirs(cache, exist_ok=True)
    readers = {"production": lambda p: read_production(p, since), "completions": read_completions, "pools": read_pools}
    with Lock(os.path.join(cache, "cache.lock"), wait):
        meta = listed or listing()
        facts = {"files": meta}
        for name in FILES:
            size, stamp = meta[name]["size"], meta[name]["stamp"]
            if size < MIN_BYTES[name]:
                raise NotAvailable("OCD's %s file is too small to be complete (%d bytes)" % (name, size))
            tag = "%s-v%d%s-%s-%d.json.gz" % (name, FACTS_VERSION, "-" + since if name == "production" else "", stamp, size)
            path = os.path.join(cache, tag)
            cached = None
            if os.path.isfile(path):
                try:
                    cached = load_json(path)
                except (OSError, ValueError, EOFError):
                    say("rebuilding unreadable OCD cache " + tag)
            if not cached:
                t = time.time()
                source = os.path.join(cache, name + ".zip")
                info = source + ".json"
                same = False
                if os.path.isfile(source) and os.path.isfile(info):
                    try:
                        with open(info, encoding="utf-8") as f:
                            same = json.load(f) == meta[name] and os.path.getsize(source) == size
                    except ValueError:
                        pass
                if not same:
                    download(name, meta[name], source)
                    with open(info, "w", encoding="utf-8") as f:
                        json.dump(meta[name], f)
                got = time.time()
                try:
                    save_json(path, readers[name](source))
                except Exception:
                    if os.path.isfile(info):
                        os.remove(info)  # the next check must fetch a clean source
                    raise
                say("ocd %s file %s: download %ds, read %ds" % (name, stamp, got - t, time.time() - got))
            facts[name] = cached or load_json(path)
            old = sorted(n for n in os.listdir(cache) if n.startswith(name + "-v") and n.endswith(".json.gz") and n != tag)
            for n in old[:-3]:
                os.remove(os.path.join(cache, n))
    facts["asOfMonth"] = as_of_month(facts["production"]["months"])
    return facts


def day(stamp):
    return dt.datetime.strptime(stamp[:8], "%Y%m%d").strftime("%Y-%m-%d")
