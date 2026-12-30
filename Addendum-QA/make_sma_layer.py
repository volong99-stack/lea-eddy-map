"""Convert the staged BLM SMA GeoJSON (Lea + Eddy pulls) into ONE web data file.

Usage:
  python -I make_sma_layer.py <lea.geojson> <eddy.geojson> <counties.js> <out.js> <stats.json>

Facts about the staged files (checked by sma_diag.py):
  * each agency code is ONE statewide/regional dissolved MultiPolygon; the BLM and
    PVT features in the Lea file are byte-identical to those in the Eddy file;
  * holes are stored as separate one-ring polygons (opposite orientation, nested),
    so membership must be decided with the EVEN-ODD rule over all rings of an agency.

Processing (no attribute is invented):
  1. merge both files, dedupe identical agency features;
  2. keep rings whose bbox touches the clip region = union of the two county
     bounding boxes, expressed as 3 non-overlapping rectangles;
  3. Douglas-Peucker simplify each ring at 0.0005 deg;
  4. Sutherland-Hodgman clip each ring to each rectangle (convex => exact; the
     even-odd parity of any interior point is preserved);
  5. round to 5 decimals, drop rings with < 4 vertices or ~zero area.
  Each output feature keeps ADMIN_AGENCY_CODE and ADMIN_UNIT_NAME (null stays null).
"""
import json, sys, math

TOL = 0.0005

def load_js_geojson(path):
    t = open(path, encoding="utf-8").read()
    return json.loads(t[t.index("=") + 1:].strip().rstrip(";"))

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

def inring(x, y, r):
    c = False; j = len(r) - 1
    for i in range(len(r)):
        xi, yi = r[i]; xj, yj = r[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            c = not c
        j = i
    return c

CATEGORY = {"BLM": "BLM", "ST": "State", "STATE": "State", "SLO": "State", "PVT": "Private",
            "USFS": "USFS", "NPS": "NPS", "DOD": "DoD", "USBR": "USBR"}

def main():
    lea, eddy, cpath, out, stats_path = sys.argv[1:6]
    counties = load_js_geojson(cpath)
    cboxes = {f["properties"]["name"]: bbox(f["geometry"]["coordinates"][0]) for f in counties["features"]}
    E, Lb = cboxes["Eddy County"], cboxes["Lea County"]
    # 3 non-overlapping rectangles covering the union of the two county bboxes
    rects = [E, (E[2], Lb[1], Lb[2], Lb[3]), (Lb[0], E[3], E[2], Lb[3])]
    rects = [r for r in rects if r[2] > r[0] and r[3] > r[1]]
    region = (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))

    agencies = {}
    src_counts = {}
    for path in (lea, eddy):
        d = json.load(open(path, encoding="utf-8"))
        name = path.replace("\\", "/").split("/")[-1]
        src_counts[name] = len(d["features"])
        for ft in d["features"]:
            p = ft["properties"]; code = p.get("ADMIN_AGENCY_CODE")
            key = json.dumps(ft["geometry"], sort_keys=True)
            prev = agencies.get(code)
            if prev is not None:
                if prev["key"] != key:
                    raise SystemExit("Agency %s differs between files; refusing to merge silently" % code)
                prev["files"].append(name); continue
            agencies[code] = {"key": key, "props": p, "geom": ft["geometry"], "files": [name]}

    features, stats = [], {"agencies": {}}
    for code, a in agencies.items():
        g = a["geom"]
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        rings_in = [r for poly in polys for r in poly]
        out_rings, considered, vin, vout = [], 0, 0, 0
        for r in rings_in:
            b = bbox(r)
            if b[2] < region[0] or b[0] > region[2] or b[3] < region[1] or b[1] > region[3]:
                continue
            considered += 1; vin += len(r)
            s = simplify_ring(r)
            if not s:
                continue
            for rect in rects:
                if b[2] < rect[0] or b[0] > rect[2] or b[3] < rect[1] or b[1] > rect[3]:
                    continue
                c = clip_rect(s, rect)
                if c:
                    out_rings.append(c); vout += len(c)
        p = a["props"]
        cat = CATEGORY.get(code, "Other federal")
        stats["agencies"][code] = {"category": cat, "unit_name": p.get("ADMIN_UNIT_NAME"), "source_files": a["files"],
                                   "source_rings_total": len(rings_in), "rings_in_clip_region": considered,
                                   "vertices_in": vin, "rings_out": len(out_rings), "vertices_out": vout}
        if not out_rings:
            continue
        features.append({"type": "Feature",
                         "properties": {"ADMIN_AGENCY_CODE": code, "ADMIN_UNIT_NAME": p.get("ADMIN_UNIT_NAME"),
                                        "ADMIN_DEPT_CODE": p.get("ADMIN_DEPT_CODE"), "category": cat},
                         "geometry": {"type": "MultiPolygon", "coordinates": [[r] for r in out_rings]}})

    # Presence / coverage inside the real county polygons (even-odd on the OUTPUT rings).
    step = 0.005
    cpolys = [(f["properties"]["name"], f["geometry"]["coordinates"][0]) for f in counties["features"]]
    fb = []
    for f in features:
        rs = [poly[0] for poly in f["geometry"]["coordinates"]]
        fb.append((f["properties"]["ADMIN_AGENCY_CODE"], rs, [bbox(r) for r in rs]))
    cover = {n: {"samples": 0, "by_code": {}, "none": 0, "multi": 0} for n, _ in cpolys}
    y = region[1] + step / 2
    while y < region[3]:
        x = region[0] + step / 2
        while x < region[2]:
            cn = next((n for n, r in cpolys if inring(x, y, r)), None)
            if cn:
                cover[cn]["samples"] += 1
                hit = []
                for code, rs, bs in fb:
                    par = False
                    for r, b in zip(rs, bs):
                        if b[0] <= x <= b[2] and b[1] <= y <= b[3] and inring(x, y, r):
                            par = not par
                    if par:
                        hit.append(code)
                for c in hit:
                    cover[cn]["by_code"][c] = cover[cn]["by_code"].get(c, 0) + 1
                if not hit: cover[cn]["none"] += 1
                if len(hit) > 1: cover[cn]["multi"] += 1
            x += step
        y += step
    # exact presence: any output vertex inside a county polygon
    vertex_presence = {}
    for code, rs, bs in fb:
        vertex_presence[code] = sorted({n for r in rs for (vx, vy) in r[:-1] for n, cr in cpolys if inring(vx, vy, cr)}) if code not in ("BLM", "PVT") else ["(see samples)"]
    stats.update({"tolerance_deg": TOL, "clip_rectangles": rects, "coverage_grid_step_deg": step,
                  "county_coverage": cover, "vertex_presence": vertex_presence, "source_feature_counts": src_counts})

    data = {"title": "Surface ownership (BLM Surface Management Agency)",
            "provenance": {"source": "BLM Surface Management Agency (SMA), BLM hub service",
                           "pulled": "2026-12-19",
                           "source_files": ["blm-sma-dynamic-1-surface-management-agency-lea.geojson",
                                            "blm-sma-dynamic-1-surface-management-agency-eddy.geojson"],
                           "processing": "Merged (BLM/PVT identical in both files), rings kept where they touch the Lea+Eddy county bounding boxes, Douglas-Peucker 0.0005 deg, clipped to those boxes, 5-decimal coordinates. Holes are stored as separate rings: use the even-odd rule."},
            "fillRule": "evenodd",
            "features": features}
    txt = "window.NM_SURFACE_OWNERSHIP=" + json.dumps(data, separators=(",", ":")) + ";\n"
    open(out, "w", encoding="utf-8", newline="\n").write(txt)
    stats["output_bytes"] = len(txt.encode("utf-8"))
    json.dump(stats, open(stats_path, "w", encoding="utf-8"), indent=1)
    print(json.dumps({k: stats[k] for k in ("output_bytes", "county_coverage", "vertex_presence")}, indent=1))
    for code, s in stats["agencies"].items():
        print(code, s)

main()
