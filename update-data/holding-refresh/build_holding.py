"""Build data/holding-accuracy.js for one map from OCD facts and the map's own case and well files.

Same logic as the verified Dec 29, 2026 build (work\\rerun\\build_rules_data.py). Facts only: which of
these facts can hold a case is decided in no-capable-well.js, not here.
Pools, case labels, set-asides, pending questions and fixed notes come from static-facts.json.
usage: build_holding.py <map root> <facts.json.gz> <onrr extract csv> <out.js>
"""
import base64
import collections
import contextlib
import csv
import gzip
import hashlib
import io
import json
import math
import os
import re
import sys

import shapely
from shapely.geometry import MultiPolygon, Polygon, shape
from shapely.strtree import STRtree

HERE = os.path.dirname(os.path.abspath(__file__))
PREFIX = "window.NM_HOLDING_ACCURACY="


def js(root, name):
    with open(os.path.join(root, "data", name), encoding="utf-8-sig") as f:
        t = f.read()
    return json.JSONDecoder().raw_decode(t[t.index("=") + 1:].lstrip())[0]


def digits(v):
    return re.sub(r"\D", "", "" if v is None else str(v))


def authorized(f):
    d = (f.get("properties") or {}).get("disp")
    return isinstance(d, str) and d.strip().lower() == "authorized"


def polygon(g):
    s = shape(g)
    return s if s.is_valid else shapely.make_valid(s)


def new_pools(used, known, names):
    """Formation entries for pools that are not in the map's tables yet, read from OCD's pool names."""
    missing = sorted(p for p in used if p not in known)
    if not missing:
        return {}
    sys.path.insert(0, HERE)
    with contextlib.redirect_stdout(io.StringIO()):
        import formations
    out = {}
    for p in missing:
        name = names.get(p)
        if not name:
            continue
        text = name.upper().replace("PENNSYLVANNIAN", "PENNSYLVANIAN")
        retired = "DO NOT USE" in text
        text = re.sub(r"[\(\[]?\s*(?:PLEASE\s+)?DO NOT USE\s*[\)\]]?", " ", text)
        found = formations.parse_pool(text)["formations"] if text.strip(" ;*-") else []
        out[p] = {"formations": found, "name": name, "basis": "pool.xml",
                  "status": "names no formation" if not found else "retired (DO NOT USE)" if retired else "ok"}
    return out


def build(root, facts, extract, static=None):
    if static is None:
        with open(os.path.join(HERE, "static-facts.json"), encoding="utf-8") as f:
            static = json.load(f)
    since = static["producingSince"]
    units = json.loads(gzip.decompress(base64.b64decode(js(root, "spacing-units.js"))))
    producing, open_records = facts["production"]["producing"], facts["completions"]
    by_id = {u[0]: u for u in units["units"]}
    wells, unit_wells, used = {}, collections.defaultdict(set), set()
    for w in js(root, "wells-points.js"):
        try:
            if not (math.isfinite(float(w[0])) and math.isfinite(float(w[1]))):
                continue
        except (TypeError, ValueError):
            continue
        api, kind, status = digits(w[2]), w[4], w[5]
        if kind not in ("Oil", "Gas") or api in wells:
            continue
        mine = open_records.get(api, [])
        on = {p for p, month in producing.get(api, {}).items() if month >= since}
        active, new = {p for p, c, _ in mine if c == "A"}, {p for p, c, _ in mine if c == "N"}
        r = {}
        if active:
            r["a"] = sorted(active)
        if new & on:
            r["n"] = sorted(new)
        if on:
            r["p"] = sorted(on)
        if not r:
            continue
        wells[api] = r
        used |= active | on | set(r.get("n", []))
        if status in ("Active", "New"):
            for pool, _, unit in mine:
                if unit in by_id and str(by_id[unit][3] or "") == pool and (pool in r.get("a", []) or pool in r.get("n", [])):
                    unit_wells[unit].add(api)

    tracts = {}

    def tract(i):
        if i not in tracts:
            tracts[i] = shapely.make_valid(MultiPolygon([Polygon(p[0], p[1:]) for p in units["geometries"][i][1]]))
        return tracts[i]

    shapes = {k: shapely.union_all([tract(i) for t in by_id[k][4] for i in t[2]])
              for k in unit_wells if by_id[k][4] and all(t[2] for t in by_id[k][4])}
    ids = list(shapes)
    tree, hits = STRtree([shapes[k] for k in ids]), {}
    features = {n: [f for f in js(root, n)["features"] if authorized(f)] for n in ("agreements.js", "participating.js", "leases.js")}
    for name in ("agreements.js", "participating.js"):
        for f in features[name]:
            if not f.get("geometry"):
                continue
            g, h = polygon(f["geometry"]), []
            shapely.prepare(g)
            for i in tree.query(g, predicate="intersects"):
                k = ids[i]
                shared = g.intersection(shapes[k]).area
                if shared / shapes[k].area >= .9:
                    h.append([k, str(by_id[k][3]), round(shared / g.area, 4), round(shared / shapes[k].area, 4)])
            if h:
                hits[str(f["properties"]["nr"])] = sorted(h)
    need = {h[0] for v in hits.values() for h in v}

    # ONRR effective date where MLRS has none (single active date only)
    dates = collections.defaultdict(set)
    with open(extract, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r["status"] == "A" and r["eff_date"]:
                m, d, y = r["eff_date"].split("/")
                dates[r["agreement"]].add("%s-%s-%s" % (y, m.zfill(2), d.zfill(2)))
    onrr = {}
    for name in ("agreements.js", "participating.js", "leases.js"):
        for f in features[name]:
            s = str(f["properties"]["nr"])
            if not f["properties"].get("eff") and len(dates[s]) == 1:
                onrr[s] = next(iter(dates[s]))

    known = set(static["pools"]) | set(js(root, "onrr-holding.js")["pools"])
    pools = dict(static["pools"])
    pools.update(new_pools(used, known, facts["pools"]))
    day = lambda name: "%s-%s-%s" % (lambda s: (s[:4], s[4:6], s[6:8]))(facts["files"][name]["stamp"])
    out = {
        "version": "20261229-ruleset", "producingSince": since,
        "sources": "OCD wcproduction (%s), wchistory (%s) and pool (%s) files, CadNSDI survey T 37, ONRR lease-agreement extract; "
                   "design 20261229-142629 and Long's rulings of Dec 29, 2026" % (day("production"), day("completions"), day("pools")),
        "asOf": {"productionThrough": facts["asOfMonth"], "productionFile": day("production"),
                 "completionFile": day("completions"), "newestRecord": facts["production"]["newestRecord"][:10]},
        "pools": pools, "caseForms": static["caseForms"], "conflicts": static["conflicts"], "wells": wells,
        "unitWells": {k: sorted(unit_wells[k]) for k in sorted(need)}, "unitHits": hits, "onrrEff": onrr,
        "onrrEnd": static["onrrEnd"], "setAside": static["setAside"], "pending": static["pending"],
        "bigEddyUnit": static["bigEddyUnit"], "notes": static["notes"],
    }
    out["asOf"]["productionMonths"] = facts["production"]["months"]
    out["asOf"]["files"] = facts["files"]
    out["dataId"] = hashlib.sha256(json.dumps(out, sort_keys=True).encode()).hexdigest()[:16]
    return out


def text_of(data):
    return PREFIX + json.dumps(data, separators=(",", ":"), ensure_ascii=True) + ";\n"


def read(path):
    with open(path, encoding="utf-8") as f:
        t = f.read()
    if not t.startswith(PREFIX):
        raise ValueError("not a holding data file: " + path)
    data = json.loads(t[len(PREFIX):].strip().rstrip(";"))
    if not isinstance(data,dict) or not all(data.get(k) for k in ("wells","unitHits","pools","producingSince")):
        raise ValueError("missing holding data")
    other = data.copy()
    digest = other.pop("dataId", None)
    if digest:
        if hashlib.sha256(json.dumps(other, sort_keys=True).encode()).hexdigest()[:16] != digest:
            raise ValueError("holding fingerprint mismatch")
    elif hashlib.sha256(open(path, "rb").read()).hexdigest() != "67e204e24bc9ae7d020f0dd28d83e572d1976ccef940420990f08688c49a69bb":
        raise ValueError("unrecognized legacy file")
    return data


if __name__ == "__main__":
    root, facts_path, extract, dest = sys.argv[1:5]
    with gzip.open(facts_path, "rt", encoding="utf-8") as f:
        data = build(root, json.load(f), extract)
    with open(dest, "w", encoding="ascii", newline="\n") as f:
        f.write(text_of(data))
    print("wells %d, cases with a unit %d, pools %d, id %s" % (len(data["wells"]), len(data["unitHits"]), len(data["pools"]), data["dataId"]))
