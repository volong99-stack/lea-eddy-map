/* NMNoCapableWell — leases / CAs / PAs with no actually-producing well, plus operator standing and the idle-well ranking.
   Lea/Eddy map, Part 20 and public. Same code both builds.
   Updated spec on F:\MapTasks-20261229\SPEC-NO-CAPABLE-WELL-BUTTONS.txt, including idle-day and operator-standing addenda.

   Capable of producing = NMOCD status exactly "Active". TA is not capable.
   Actually producing = Active and not in NM_IDLE_WELLS.
   Shut-in capable = Active and in NM_IDLE_WELLS.
   A case is listed when no actually-producing well is inside its polygon.
   Reason: SHUT-IN ONLY if it has a shut-in capable well; otherwise NO CAPABLE WELL.
   TA-only tag: no Active well, and at least one status exactly "Temporary Abandonment".
   Listed leases past primary term sort to the top.
   PAs are read from window.NM_PARTICIPATING (data/participating.js) when that file has features.
   Highlight uses its own overlay and does not turn other layers on.
   Dec 29 rulings: a well is inside a case if its surface point OR recorded bottom hole is inside.
   Listed leases, CAs and PAs are Authorized only. Operator standing follows the 14-month amended rule,
   with the former 15-month allowance calculation retained for comparison only.
   Dec 29 take-point ruling (Long, relayed by Muse): "Surface hole location for vertical wells is ok, for
   horizontal wells, it can be misleading. Only the take points matters. Production comes from the take points."
   Dec 29 drop-the-segments decision (Long, relayed by Muse): DROP THE SEGMENTS. Points only. Supersedes the
   earlier segment version (08DB5440), which also counted the straight line between consecutive bottom holes.
   Applied with the data the map has (data/bottom-holes.js directionFlag and bottomHoleRecords; no take-point
   fields exist in the map data):
   - Vertical (V) wells: unchanged, surface point OR primary recorded bottom hole.
   - Horizontal (H) and directional (D) wells: the surface point does not count. The well is inside a case
     only when a recorded bottom hole point (every bottomHoleRecords entry, plus the primary bottomHole if it
     is not among them) is inside the case. No straight lines are drawn between bottom-hole records, so a
     lateral that passes through a case with no recorded bottom hole inside it does not hold that case.
     H/D wells with no usable bottom hole cannot hold a case.
   - No direction flag (blank, or the well is absent from bottom-holes.js): unchanged, surface point OR
     primary recorded bottom hole when one exists; surface point only when none exists.
   The bottom hole is the toe end of the well as the data records it, not a surveyed take point; true
   take points are not in the map data.
   Dec 29 ONRR association build (Long, relayed by Muse): direct lease holding keeps the points-only test above
   and is not formation specific. CAs, PAs and units require a producing well whose pool formation matches the
   case formation, bounded for units and PAs by the formations the unit specifies. A lease with an active (A)
   ONRR commitment to a held agreement is removed from the lease list as AGREEMENT HELD.
   Only cases absent from the ONRR extract use overlap fallback (>=98% of the lease inside the agreement/PA).
*/
(function (root) {
  "use strict";

  var CELL = 0.02;
  var ACTIVE = "Active";
  var TA = "Temporary Abandonment";
  // Dec 29 drop-the-segments decision: H/D wells count by recorded bottom hole points only. The segment
  // code below is kept but inactive; no straight lines between bottom-hole records are built or tested.
  var SEGMENTS_ENABLED = false;

  function digits(v) { return String(v == null ? "" : v).replace(/\D/g, ""); }

  // operator-links.js rewrites well[6] to a consolidated corporate family and keeps
  // the OCD-recorded operator in recordedFor(tuple). Standing is per recorded operator.
  function recordedOperator(w) {
    var links = root.NMOperatorLinks;
    if (links && typeof links.recordedFor === "function") {
      var rec = links.recordedFor(w);
      if (rec != null && String(rec) !== "") return String(rec);
    }
    return w && w[6] != null ? String(w[6]) : "";
  }

  function loadScriptOnce(src) {
    return new Promise(function (resolve, reject) {
      var existing = document.querySelector('script[data-nocap-src="' + src + '"]');
      if (existing) {
        if (existing.getAttribute("data-nocap-loaded") === "1") return resolve();
        existing.addEventListener("load", function () { resolve(); });
        existing.addEventListener("error", function () { reject(new Error("Could not load " + src)); });
        return;
      }
      var s = document.createElement("script");
      s.src = src;
      s.async = true;
      s.setAttribute("data-nocap-src", src);
      s.onload = function () { s.setAttribute("data-nocap-loaded", "1"); resolve(); };
      s.onerror = function () { reject(new Error("Could not load " + src)); };
      document.body.appendChild(s);
    });
  }

  function ensureGlobal(globalName, src) {
    if (root[globalName]) return Promise.resolve(root[globalName]);
    var loader = (typeof loadScript === "function") ? loadScript : loadScriptOnce;
    return Promise.resolve().then(function () { return loader(src); }).then(function () {
      if (!root[globalName]) throw new Error(src + " loaded but " + globalName + " is missing");
      return root[globalName];
    });
  }

  function getMap() {
    if (root.map && root.map.fitBounds) return root.map;
    try { if (typeof map !== "undefined" && map && map.fitBounds) return map; } catch (e) {}
    return null;
  }
  function getL() {
    if (root.L) return root.L;
    try { if (typeof L !== "undefined") return L; } catch (e) {}
    return null;
  }

  function onSegment(px, py, ax, ay, bx, by) {
    var dx = bx - ax, dy = by - ay;
    if (dx === 0 && dy === 0) return px === ax && py === ay;
    var cross = (px - ax) * dy - (py - ay) * dx;
    var scale = Math.abs(dx) + Math.abs(dy) + 1;
    if (Math.abs(cross) > 1e-12 * scale) return false;
    var dot = (px - ax) * dx + (py - ay) * dy;
    if (dot < -1e-12) return false;
    var len2 = dx * dx + dy * dy;
    if (dot - len2 > 1e-12) return false;
    return true;
  }

  function ringState(px, py, ring) {
    var inside = false;
    for (var i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      var xi = ring[i][0], yi = ring[i][1];
      var xj = ring[j][0], yj = ring[j][1];
      if (onSegment(px, py, xj, yj, xi, yi)) return 2;
      var intersect = ((yi > py) !== (yj > py)) &&
        (px < (xj - xi) * (py - yi) / (yj - yi) + xi);
      if (intersect) inside = !inside;
    }
    return inside ? 1 : 0;
  }

  function polygonContains(px, py, rings) {
    if (!rings || !rings.length) return false;
    var outer = ringState(px, py, rings[0]);
    if (outer === 2) return true;
    if (outer === 0) return false;
    for (var h = 1; h < rings.length; h++) {
      var hs = ringState(px, py, rings[h]);
      if (hs === 2) return true;
      if (hs === 1) return false;
    }
    return true;
  }

  function geometryContains(px, py, geom) {
    if (!geom) return false;
    if (geom.type === "Polygon") return polygonContains(px, py, geom.coordinates);
    if (geom.type === "MultiPolygon") {
      var parts = geom.coordinates || [];
      for (var i = 0; i < parts.length; i++) if (polygonContains(px, py, parts[i])) return true;
    }
    return false;
  }

  function orient(ax, ay, bx, by, cx, cy) {
    var v = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
    var scale = (Math.abs(bx - ax) + Math.abs(by - ay)) * (Math.abs(cx - ax) + Math.abs(cy - ay)) + 1e-300;
    if (Math.abs(v) <= 1e-12 * scale) return 0;
    return v > 0 ? 1 : -1;
  }
  function withinBox(px, py, ax, ay, bx, by) {
    return px >= Math.min(ax, bx) - 1e-12 && px <= Math.max(ax, bx) + 1e-12 &&
      py >= Math.min(ay, by) - 1e-12 && py <= Math.max(ay, by) + 1e-12;
  }
  // Closed segments: touching at an end or overlapping collinearly counts as intersecting.
  function segmentsIntersect(ax, ay, bx, by, cx, cy, dx, dy) {
    var o1 = orient(ax, ay, bx, by, cx, cy), o2 = orient(ax, ay, bx, by, dx, dy);
    var o3 = orient(cx, cy, dx, dy, ax, ay), o4 = orient(cx, cy, dx, dy, bx, by);
    if (o1 !== o2 && o3 !== o4 && o1 !== 0 && o2 !== 0 && o3 !== 0 && o4 !== 0) return true;
    if (o1 === 0 && withinBox(cx, cy, ax, ay, bx, by)) return true;
    if (o2 === 0 && withinBox(dx, dy, ax, ay, bx, by)) return true;
    if (o3 === 0 && withinBox(ax, ay, cx, cy, dx, dy)) return true;
    if (o4 === 0 && withinBox(bx, by, cx, cy, dx, dy)) return true;
    return false;
  }
  function segmentHitsRings(ax, ay, bx, by, rings) {
    for (var r = 0; r < (rings || []).length; r++) {
      var ring = rings[r] || [];
      for (var i = 0, j = ring.length - 1; i < ring.length; j = i++) {
        if (segmentsIntersect(ax, ay, bx, by, ring[j][0], ring[j][1], ring[i][0], ring[i][1])) return true;
      }
    }
    return false;
  }
  // A segment is inside a case if either end is inside (boundary counts) or it touches/crosses any ring edge.
  function segmentHitsGeometry(ax, ay, bx, by, geom) {
    if (!geom) return false;
    if (geometryContains(ax, ay, geom) || geometryContains(bx, by, geom)) return true;
    if (geom.type === "Polygon") return segmentHitsRings(ax, ay, bx, by, geom.coordinates);
    if (geom.type === "MultiPolygon") {
      var parts = geom.coordinates || [];
      for (var i = 0; i < parts.length; i++) if (segmentHitsRings(ax, ay, bx, by, parts[i])) return true;
    }
    return false;
  }

  function geomBBox(geom) {
    var minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    function walk(c) {
      if (!c) return;
      if (typeof c[0] === "number") {
        if (c[0] < minX) minX = c[0];
        if (c[0] > maxX) maxX = c[0];
        if (c[1] < minY) minY = c[1];
        if (c[1] > maxY) maxY = c[1];
        return;
      }
      for (var i = 0; i < c.length; i++) walk(c[i]);
    }
    if (geom) walk(geom.coordinates);
    if (!isFinite(minX)) return null;
    return [minX, minY, maxX, maxY];
  }

  function cellKey(ix, iy) { return ix + ":" + iy; }
  // Grid entries are well points (surface or bottom-hole copies, with surfacePoint naming the owning well) and,
  // for H/D wells, segments between recorded bottom holes. A segment is filed in every cell its bounding box
  // covers, so a segment that crosses a case is found even when both ends lie outside the case bbox.
  function buildIndex(points) {
    var grid = new Map();
    function file(k, p) {
      var bucket = grid.get(k);
      if (!bucket) { bucket = []; grid.set(k, bucket); }
      bucket.push(p);
    }
    for (var i = 0; i < points.length; i++) {
      var p = points[i];
      if (p.seg) {
        var x0 = Math.floor(p.bbox[0] / CELL), x1 = Math.floor(p.bbox[2] / CELL);
        var y0 = Math.floor(p.bbox[1] / CELL), y1 = Math.floor(p.bbox[3] / CELL);
        for (var gx = x0; gx <= x1; gx++) for (var gy = y0; gy <= y1; gy++) file(cellKey(gx, gy), p);
      } else {
        file(cellKey(Math.floor(p.lng / CELL), Math.floor(p.lat / CELL)), p);
      }
    }
    return grid;
  }
  function candidates(grid, bbox) {
    var out = [];
    if (!grid || !bbox) return out;
    var segSeen = null;
    var ix0 = Math.floor(bbox[0] / CELL), ix1 = Math.floor(bbox[2] / CELL);
    var iy0 = Math.floor(bbox[1] / CELL), iy1 = Math.floor(bbox[3] / CELL);
    for (var ix = ix0; ix <= ix1; ix++) {
      for (var iy = iy0; iy <= iy1; iy++) {
        var bucket = grid.get(cellKey(ix, iy));
        if (!bucket) continue;
        for (var i = 0; i < bucket.length; i++) {
          var p = bucket[i];
          if (p.seg) {
            if (p.bbox[2] < bbox[0] || p.bbox[0] > bbox[2] || p.bbox[3] < bbox[1] || p.bbox[1] > bbox[3]) continue;
            if (!segSeen) segSeen = new Set();
            if (segSeen.has(p)) continue;
            segSeen.add(p);
            out.push(p);
            continue;
          }
          if (p.lng < bbox[0] || p.lng > bbox[2] || p.lat < bbox[1] || p.lat > bbox[3]) continue;
          out.push(p);
        }
      }
    }
    return out;
  }
  function hitsInside(grid, geom, bbox) {
    var cand = candidates(grid, bbox);
    var out = [];
    var seen = null;
    for (var i = 0; i < cand.length; i++) {
      var p = cand[i];
      var well = p.surfacePoint || p;
      if (seen && seen.has(well)) continue;
      var hit = p.seg ? segmentHitsGeometry(p.ax, p.ay, p.bx, p.by, geom) : geometryContains(p.lng, p.lat, geom);
      if (hit) {
        if (!seen) seen = new Set();
        seen.add(well);
        out.push(well);
      }
    }
    return out;
  }

  function isCompactBottoms(d) {
    return !!(d && d.provenance && d.wells);
  }

  function usableLatLng(lat, lng) {
    if (typeof lat !== "number" || typeof lng !== "number" || !isFinite(lat) || !isFinite(lng)) return false;
    if (Math.abs(lat) > 90 || Math.abs(lng) > 180 || (lat === 0 && lng === 0)) return false;
    return true;
  }
  function directionOf(e) {
    var f = e && e.directionFlag != null ? String(e.directionFlag).trim().toUpperCase() : "";
    return f;
  }

  // api -> { lat, lng (primary bottom hole, or null), flag, pts: [[lng, lat], ...] (every usable recorded
  // bottom hole in stored order, primary appended if it is not among them), records (raw count) }
  function indexBottoms(d) {
    var out = new Map();
    if (!d) return out;
    var compact = isCompactBottoms(d);
    var src = compact ? d.wells : d;
    Object.keys(src).forEach(function (key) {
      var e = src[key];
      if (!e) return;
      var lat = null, lng = null, flag = "", pts = [], records = 0;
      if (compact) {
        if (!Array.isArray(e) || e.length < 10) return;
        if (usableLatLng(e[8], e[9])) { lat = e[8]; lng = e[9]; pts.push([lng, lat]); }
        records = 1;
      } else {
        flag = directionOf(e);
        if (e.bottomHole && usableLatLng(e.bottomHole.latitude, e.bottomHole.longitude)) {
          lat = e.bottomHole.latitude; lng = e.bottomHole.longitude;
        }
        var recs = Array.isArray(e.bottomHoleRecords) ? e.bottomHoleRecords : [];
        records = recs.length;
        for (var i = 0; i < recs.length; i++) {
          var r = recs[i];
          if (r && usableLatLng(r.latitude, r.longitude)) pts.push([r.longitude, r.latitude]);
        }
        if (lat != null) {
          var found = false;
          for (var j = 0; j < pts.length; j++) if (pts[j][0] === lng && pts[j][1] === lat) { found = true; break; }
          if (!found) pts.push([lng, lat]);
        }
      }
      if (lat == null && !pts.length) return;
      out.set(digits(key), { lat: lat, lng: lng, flag: flag, pts: pts, records: records });
    });
    return out;
  }

  function parseDay(s) {
    if (!s) return null;
    var m = String(s).match(/^(\d{4})-(\d{2})-(\d{2})/);
    if (!m) return null;
    return Date.UTC(+m[1], +m[2] - 1, +m[3]);
  }
  function todayUTC(d) {
    d = d || new Date();
    return Date.UTC(d.getFullYear(), d.getMonth(), d.getDate());
  }
  function addYears(utc, years) {
    var d = new Date(utc);
    var y = d.getUTCFullYear() + years;
    var m = d.getUTCMonth();
    var day = d.getUTCDate();
    var last = new Date(Date.UTC(y, m + 1, 0)).getUTCDate();
    return Date.UTC(y, m, Math.min(day, last));
  }
  function endOfMonthUTC(ym) {
    var m = String(ym || "").match(/^(\d{4})-(\d{2})/);
    if (!m) return null;
    return Date.UTC(+m[1], +m[2], 0);
  }
  function daysIdle(last, today) {
    var end = endOfMonthUTC(last);
    if (end == null) return null;
    return Math.round((todayUTC(today) - end) / 86400000);
  }

  function termFlag(props, today) {
    var exp = props && props.exp;
    var now = todayUTC(today);
    if (exp) {
      var e = parseDay(exp);
      if (e != null && e < now) return { past: true, basis: "exp date" };
      return { past: false, basis: "" };
    }
    var eff = props && props.eff;
    var start = parseDay(eff);
    if (start == null) return { past: false, basis: "" };
    if (addYears(start, 10) < now) return { past: true, basis: "eff + 10 yr (est.)" };
    return { past: false, basis: "" };
  }

  function isCA(feature) {
    var prod = String((feature.properties && feature.properties.prod) || "");
    return prod.indexOf("COMMUNITIZATION") !== -1;
  }
  function isPlugged(status) {
    return String(status || "").indexOf("Plugged") !== -1;
  }

  var state = {
    ready: null,
    prep: null,
    panel: null,
    highlight: null,
    current: null,
    standing: null
  };

  function prepare(wells, idleSrc, bottomSrc) {
    var byApi = new Map();
    var producing = [], shutin = [], active = [], ta = [];
    var idleWells = (idleSrc && idleSrc.wells) || {};
    var idleSet = new Set(Object.keys(idleWells).map(digits));
    for (var i = 0; i < wells.length; i++) {
      var w = wells[i];
      var p = {
        lng: Number(w[0]),
        lat: Number(w[1]),
        api: digits(w[2]),
        apiRaw: w[2] == null ? "" : String(w[2]),
        name: w[3] == null ? "" : String(w[3]),
        status: w[5] == null ? "" : String(w[5]),
        operator: recordedOperator(w)
      };
      if (!isFinite(p.lng) || !isFinite(p.lat)) continue;
      byApi.set(p.api, p);
      if (p.status === ACTIVE) {
        active.push(p);
        if (idleSet.has(p.api)) shutin.push(p);
        else producing.push(p);
      } else if (p.status === TA) ta.push(p);
    }
    var idlePts = [];
    var unmatched = 0;
    Object.keys(idleWells).forEach(function (api) {
      var rec = idleWells[api] || {};
      var pt = byApi.get(digits(api));
      if (!pt) { unmatched++; return; }
      idlePts.push({
        lng: pt.lng, lat: pt.lat, api: digits(api),
        name: pt.name, status: pt.status || rec.status || "",
        operator: pt.operator, last: rec.last || "", months: rec.months
      });
    });
    var bottoms = indexBottoms(bottomSrc);
    function isLateral(b) { return !!b && (b.flag === "H" || b.flag === "D"); }
    function wellIndex(points) {
      if (!bottoms.size) return buildIndex(points);
      var all = [];
      for (var k = 0; k < points.length; k++) {
        var p0 = points[k];
        var b = bottoms.get(p0.api);
        if (isLateral(b)) {
          // Take-point ruling: H/D wells are placed by recorded bottom holes only, never by the surface hole.
          var pts = b.pts, prev = null;
          for (var q = 0; q < pts.length; q++) {
            var c = pts[q];
            if (prev && prev[0] === c[0] && prev[1] === c[1]) continue;
            p0.hasBottom = true;
            all.push(Object.assign({}, p0, { lng: c[0], lat: c[1], surfacePoint: p0 }));
            if (prev && SEGMENTS_ENABLED) {
              all.push({
                seg: true, ax: prev[0], ay: prev[1], bx: c[0], by: c[1], surfacePoint: p0,
                bbox: [Math.min(prev[0], c[0]), Math.min(prev[1], c[1]), Math.max(prev[0], c[0]), Math.max(prev[1], c[1])]
              });
            }
            prev = c;
          }
          continue;
        }
        all.push(p0);
        if (!b || b.lat == null || (b.lng === p0.lng && b.lat === p0.lat)) continue;
        p0.hasBottom = true;
        all.push(Object.assign({}, p0, { lng: b.lng, lat: b.lat, surfacePoint: p0 }));
      }
      return buildIndex(all);
    }
    var geomStats = null;
    if (bottoms.size) {
      geomStats = { V: 0, H: 0, D: 0, blankWithBottom: 0, blankNoBottom: 0, notInBottomData: 0, otherFlag: 0,
        lateralNoBottom: 0, lateralMultiRecord: 0, multiRecordAll: 0, lateralSegments: 0, surfaceFallback: 0 };
      byApi.forEach(function (p) {
        var b = bottoms.get(p.api);
        if (!b) { geomStats.notInBottomData++; geomStats.surfaceFallback++; return; }
        if (b.records > 1) geomStats.multiRecordAll++;
        if (b.flag === "V") geomStats.V++;
        else if (b.flag === "H" || b.flag === "D") {
          geomStats[b.flag]++;
          if (!b.pts.length) geomStats.lateralNoBottom++;
          if (b.pts.length > 1) { geomStats.lateralMultiRecord++; geomStats.lateralSegments += b.pts.length - 1; }
        } else if (b.flag === "") {
          if (b.lat == null) { geomStats.blankNoBottom++; geomStats.surfaceFallback++; } else geomStats.blankWithBottom++;
        } else geomStats.otherFlag++;
      });
    }
    var bottomApis = new Set();
    for (var wi = 0; wi < wells.length; wi++) {
      var wa = digits(wells[wi][2]);
      if (bottoms.has(wa)) bottomApis.add(wa);
    }
    return {
      formationWells: indexFormationWells(bottomSrc),
      byApi: byApi,
      wells: wells,
      bottomsReady: !!bottomSrc,
      bottomCount: bottomApis.size,
      geomStats: geomStats,
      producingIdx: wellIndex(producing),
      shutinIdx: wellIndex(shutin),
      activeIdx: wellIndex(active),
      taIdx: wellIndex(ta),
      idleIdx: wellIndex(idlePts),
      producingCount: producing.length,
      shutinCount: shutin.length,
      activeCount: active.length,
      taCount: ta.length,
      unmatchedIdle: unmatched,
      lastFullMonth: (idleSrc && idleSrc.last_full_month) || "2026-10",
      idleWells: idleWells
    };
  }

  function allowanceFor(n) {
    if (n <= 100) return Math.min(2, n * 0.5);
    if (n <= 500) return 5;
    if (n <= 1000) return 7;
    return 10;
  }

  function computeStanding(wells, prep) {
    var ops = new Map();
    function rec(name) {
      var o = ops.get(name);
      if (!o) {
        o = { operator: name, wells: 0, producing: 0, shutin: 0, against: 0, oldAgainst: 0 };
        ops.set(name, o);
      }
      return o;
    }
    var idleWells = prep.idleWells || {};
    for (var i = 0; i < wells.length; i++) {
      var w = wells[i];
      var name = recordedOperator(w);
      if (!name) name = "(no operator)";
      var o = rec(name);
      o.wells++;
      var status = w[5] == null ? "" : String(w[5]);
      var api = digits(w[2]);
      var idle = idleWells[api];
      if (status === ACTIVE) {
        if (idle) o.shutin++;
        else o.producing++;
      }
      if (!idle) continue;
      var months = Number(idle.months);
      if (!(months >= 14)) continue;
      if (isPlugged(status)) continue;
      if (status === TA) continue;
      o.against++;
      if (months >= 15) o.oldAgainst++;
    }
    var bad = [], good = [];
    var summary = { oldBad: 0, oldGood: 0, oldWells: 0, amendedWells: 0, wells: 0 };
    ops.forEach(function (o) {
      // Former allowance is retained only to show the old-rule comparison.
      o.allowance = allowanceFor(o.wells);
      o.oldGood = !(o.oldAgainst > o.allowance);
      o.oldVerdict = o.oldGood ? "In good standing" : "Not in good standing";
      // The amended rule has no numeric allowance. Counted inactive wells are a data flag
      // for review, not a final determination of compliance.
      o.good = o.against === 0;
      o.verdict = o.good ? "No 14-month inactive wells found" : "Has 14-month inactive wells - review";
      o.share = o.wells ? o.against / o.wells : 0;
      summary.wells += o.wells;
      summary.oldWells += o.oldAgainst;
      summary.amendedWells += o.against;
      if (o.oldGood) summary.oldGood++; else summary.oldBad++;
      if (o.good) good.push(o); else bad.push(o);
    });
    bad.sort(function (a, b) {
      if (b.against !== a.against) return b.against - a.against;
      return a.operator.localeCompare(b.operator);
    });
    good.sort(function (a, b) { return a.operator.localeCompare(b.operator); });
    var badNames = new Set(bad.map(function (o) { return o.operator; }));
    return { bad: bad, good: good, badNames: badNames, operators: ops.size, summary: summary };
  }

  function idleDetail(prep, geom, bbox, today) {
    var hits = hitsInside(prep.idleIdx, geom, bbox).map(function (p) {
      return { api: p.api, name: p.name, status: p.status, last: p.last, days: daysIdle(p.last, today) };
    });
    hits.sort(function (a, b) {
      var da = a.days == null ? -1 : a.days;
      var db = b.days == null ? -1 : b.days;
      if (db !== da) return db - da;
      return String(a.api).localeCompare(String(b.api));
    });
    var longest = null;
    for (var i = 0; i < hits.length; i++) {
      if (hits[i].days != null && (longest == null || hits[i].days > longest)) longest = hits[i].days;
    }
    return { idle: hits, idleCount: hits.length, longestIdle: longest };
  }

  function operatorFlag(prep, geom, bbox, standing) {
    var act = hitsInside(prep.activeIdx, geom, bbox);
    if (!act.length) return false;
    for (var i = 0; i < act.length; i++) {
      if (!standing.badNames.has(act[i].operator)) return false;
    }
    return true;
  }

  function isAuthorized(f) {
    var d = f && f.properties && f.properties.disp;
    return typeof d === "string" && d.trim().toLowerCase() === "authorized";
  }

  // Dec 29 ONRR association build. Lease commitments come from the ONRR extract.
  // Only Authorized cases with no ONRR rows use the precomputed >=98% overlap fallback.
  function holdingSerial(f) {
    return f && f.properties && f.properties.nr != null ? String(f.properties.nr) : "";
  }
  function usableFormation(p) {
    return !!p && (p.all || p.kind === "interval" || (p.formations && p.formations.length > 0));
  }
  function selectFormation(c, options) {
    options = options || {};
    if (!c) return { raw: "", kind: "unknown", formations: [], excluded: [], source: "none" };
    var chosen, source;
    if (c.source === "ONRR" && usableFormation(c.onrrForm)) {
      chosen = c.onrrForm; source = "ONRR";
    } else if (c.source !== "ONRR") {
      chosen = c.mapForm; source = "map frmtn (uncovered case)";
    } else if (!options.noFormationFallback && usableFormation(c.mapForm)) {
      chosen = c.mapForm; source = "map frmtn (ONRR label names no formation)";
    } else {
      chosen = c.onrrForm; source = "ONRR";
    }
    chosen = chosen || { raw: "", kind: "unknown", formations: [], excluded: [] };
    return Object.assign({}, chosen, { source: source });
  }
  function unitBound(c, options) {
    options = options || {};
    if (!c) return { raw: "", kind: "unknown", formations: [], excluded: [], source: "none" };
    // The unit agreement's own map record states the formations the unit unitizes.
    if (!options.unitUseOnrr && usableFormation(c.mapForm))
      return Object.assign({}, c.mapForm, { source: "map unit frmtn" });
    return selectFormation(c, options);
  }

  // Approximate Permian Basin order, shallow to deep. Used only for unit interval descriptions.
  var STRATA = {
    "SANTA ROSA":[-1,-1], "SALADO":[0,0], "TANSILL":[1,1], "YATES":[2,2],
    "SEVEN RIVERS":[3,3], "QUEEN":[4,4], "PENROSE":[4,4], "GRAYBURG":[5,5],
    "SAN ANDRES":[6,6], "BELL CANYON":[3,3], "CHERRY CANYON":[4,5],
    "BRUSHY CANYON":[6,6], "DELAWARE":[3,6], "GLORIETA":[7,7],
    "PADDOCK":[8,8], "BLINEBRY":[9,9], "TUBB":[10,10], "DRINKARD":[11,11],
    "YESO":[7,11], "ABO":[12,12], "AVALON":[8,8], "BONE SPRING":[8,12],
    "WOLFCAMP":[13,13], "WOLFBONE":[8,13], "UPPER PENNSYLVANIAN":[14,15],
    "CISCO":[14,14], "CANYON":[15,15], "MIDDLE PENNSYLVANIAN":[16,16],
    "STRAWN":[16,16], "ATOKA":[17,17], "MORROW":[18,18],
    "LOWER PENNSYLVANIAN":[18,18], "PENNSYLVANIAN":[14,18],
    "CHESTER":[19,19], "MISSISSIPPIAN":[19,19], "BARNETT":[19,19],
    "DEVONIAN":[20,20], "SILURIAN":[21,21], "FUSSELMAN":[21,21],
    "ORDOVICIAN":[22,22], "MONTOYA":[22,22], "SIMPSON":[22,22],
    "MCKEE":[22,22], "ELLENBURGER":[22,22]
  };
  function intervalMatch(spec, wf) {
    var u = String(spec.raw || "").toUpperCase().replace(/\s+/g, " ");
    var b = spec.bounds || [];
    var w = STRATA[wf.f];
    if (!w || !b.length || /\b(FT|FEET)\b|\d/.test(u)) return "unresolved";
    var a = STRATA[b[0].f], z = b.length > 1 ? STRATA[b[1].f] : null;
    if (!a) return "unresolved";
    if (/\bBELOW\b|\bUNDER\b/.test(u)) {
      var edge = /BELOW (?:THE )?BASE/.test(u) ? a[1] : a[0];
      if (w[0] > edge || (/BELOW (?:THE )?TOP/.test(u) && w[0] === edge)) return "match";
      if (w[1] < edge || (w[1] === edge && /BELOW (?:THE )?BASE/.test(u))) return "different";
      return "unresolved";
    }
    if (/^SURFACE TO\b/.test(u)) {
      // Upper boundary inclusions are evaluated by whole-formation ranges.
      if (w[1] <= a[1] && (w[1] < a[0] || /BASE/.test(u) && w[0] === a[0] && w[1] === a[1])) return "match";
      if (w[0] > a[1]) return "different";
      if (/BASE/.test(u) && w[1] < a[0]) return "match";
      return "unresolved";
    }
    if (/\bTO\b/.test(u) && b.length === 2 && z) {
      if (w[0] >= a[0] && w[1] <= z[1] &&
          !(/^TOP OF .* TO (?:THE )?TOP OF/.test(u) && w[1] >= z[0])) return "match";
      if (w[1] < a[0] || w[0] > z[1]) return "different";
      if (/^TOP OF .* TO (?:THE )?TOP OF/.test(u) && w[0] > z[1]) return "different";
      return "unresolved";
    }
    return "unresolved";
  }

  function singleMatch(a, w, parents) {
    if (a.f === w.f) {
      if (a.sub && w.sub && a.sub !== w.sub) return "different";
      return "match";
    }
    if ((parents[w.f] || []).indexOf(a.f) !== -1) return "match";
    if ((parents[a.f] || []).indexOf(w.f) !== -1) return "unresolved";
    var combined = { "WOLFBONE":["WOLFCAMP","BONE SPRING","AVALON"],
      "PERMO PENNSYLVANIAN":["WOLFCAMP","ABO","PENNSYLVANIAN","UPPER PENNSYLVANIAN","CISCO","CANYON"] };
    if ((combined[a.f] || []).indexOf(w.f) !== -1 || (combined[w.f] || []).indexOf(a.f) !== -1) return "unresolved";
    return "different";
  }

  function formationMatch(spec, pool, parents, options) {
    options = options || {};
    if (!spec || !usableFormation(spec)) return "unresolved";
    if (!pool || !pool.formations || !pool.formations.length) return "unresolved";
    var uncertain = false, matched = 0;
    for (var j = 0; j < pool.formations.length; j++) {
      var w = pool.formations[j], one = "different";
      var excluded = false;
      (spec.excluded || []).forEach(function (e) {
        if (e.f === w.f && (!e.sub || e.sub === w.sub)) excluded = true;
      });
      if (excluded) continue;
      if (spec.all) one = "match";
      else if (spec.kind === "interval") one = options.noIntervals ? "unresolved" : intervalMatch(spec, w);
      else {
        for (var i = 0; i < spec.formations.length; i++) {
          var m = singleMatch(spec.formations[i], w, parents);
          if (m === "match") { one = "match"; break; }
          if (m === "unresolved") one = "unresolved";
        }
      }
      if (one === "match") matched++;
      if (one === "unresolved") uncertain = true;
    }
    if (matched) {
      if (options.strictCommingled && matched !== pool.formations.length) return "unresolved";
      return "match";
    }
    return uncertain ? "unresolved" : "different";
  }

  // Compare a narrow formation with the parent unit's specified bound.
  function wellInUnit(bound, pool, parents, options) {
    if (!pool || !pool.formations || !pool.formations.length) return "unresolved";
    return formationMatch(bound, pool, parents, options);
  }

  function buildHolding(prep, data, agreements, pas, options) {
    options = options || {};
    var parents = data.parents || {};
    var wells = prep.formationWells || new Map();
    var result = { data: data, cases: new Map(), leaseHeld: new Map(), options: options };
    var all = [];
    (agreements || []).forEach(function (f) { if (isAuthorized(f)) all.push(f); });
    (pas || []).forEach(function (f) { if (isAuthorized(f)) all.push(f); });

    function poolOf(id) {
      return id == null ? null : (data.pools[String(id)] || null);
    }
    function test(c, f, spec, bound, w) {
      var info = wells.get(w.api);
      var candidatesPools = [];
      if (info) {
        if (info.lateral) {
          info.points.forEach(function (p) {
            if (geometryContains(p.lng, p.lat, f.geometry)) candidatesPools.push(p);
          });
        } else {
          candidatesPools.push({ pool: info.primary, lng: null, lat: null });
        }
      }
      if (!candidatesPools.length) candidatesPools.push({ pool: null });
      var unresolved = false, first = null, reason = "";
      for (var i = 0; i < candidatesPools.length; i++) {
        var p = candidatesPools[i], pool = poolOf(p.pool);
        var m = formationMatch(spec, pool, parents, options);
        var why = "formation unresolved";
        if (c.type === "PA" && !options.ignoreUnitBound) {
          // Match the individual pool formation against both the PA and its parent unit.
          if (pool && pool.formations && pool.formations.length) {
            var accepted = [], paUnresolved = false, boundUnresolved = false, paAny = false;
            pool.formations.forEach(function (wf) {
              var single = { formations: [wf] };
              var pm = formationMatch(spec, single, parents, options);
              if (pm === "different") return;
              paAny = true;
              if (pm === "unresolved") { paUnresolved = true; return; }
              if (!bound || !usableFormation(bound)) {
                if (options.lenientUnitBound) accepted.push(wf);
                else boundUnresolved = true;
                return;
              }
              var bm = formationMatch(bound, single, parents, options);
              if (bm === "match") accepted.push(wf);
              else if (bm === "unresolved") boundUnresolved = true;
            });
            if (accepted.length) {
              m = options.strictCommingled && accepted.length !== pool.formations.length ? "unresolved" : "match";
            } else if (paUnresolved || boundUnresolved || !usableFormation(spec)) {
              m = "unresolved";
              if (boundUnresolved) why = "unit bound unresolved";
            } else {
              m = "different";
              if (paAny) why = "outside unit formations";
            }
          } else {
            m = "unresolved";
          }
        } else if (c.type === "UNIT" && !options.ignoreUnitBound && m === "match") {
          // A unit cannot hold through a formation that its own unit record does not specify.
          var acceptedUnit = pool.formations.filter(function (wf) {
            var single = { formations: [wf] };
            return formationMatch(spec, single, parents, options) === "match" &&
              (!bound || !usableFormation(bound) || formationMatch(bound, single, parents, options) === "match");
          });
          if (!acceptedUnit.length) {
            var possible = pool.formations.some(function (wf) {
              var single = { formations: [wf] };
              return formationMatch(spec, single, parents, options) === "match" &&
                formationMatch(bound, single, parents, options) === "unresolved";
            });
            m = possible ? "unresolved" : "different";
            why = possible ? "unit bound unresolved" : "outside unit formations";
          }
        }
        var ev = {
          api: w.apiRaw || w.api, name: w.name, pool: p.pool == null ? "" : String(p.pool),
          poolName: pool ? pool.name : null,
          formations: pool ? pool.formations.map(function (x) { return (x.sub ? x.sub + " " : "") + x.f; }) : [],
          match: m, why: m === "different" ? (why === "outside unit formations" ? why : "different formation") :
            m === "unresolved" ? why : "match",
          lng: p.lng, lat: p.lat
        };
        if (!first) first = ev;
        if (m === "match") return ev;
        if (m === "unresolved" && !unresolved) { unresolved = true; first = ev; }
      }
      return first;
    }

    all.forEach(function (f) {
      var s = holdingSerial(f), c = data.cases[s];
      if (!c) throw new Error("ONRR holding data has no entry for " + s);
      var spec = selectFormation(c, options);
      var bound = null, parent = null;
      if (c.type === "PA") {
        parent = c.parent ? data.cases[c.parent] : null;
        bound = parent ? unitBound(parent, options) : null;
      } else if (c.type === "UNIT") {
        bound = unitBound(c, options);
      }
      var bbox = geomBBox(f.geometry);
      var producing = bbox ? hitsInside(prep.producingIdx, f.geometry, bbox) : [];
      var evidence = producing.map(function (w) { return test(c, f, spec, bound, w); });
      var heldWells = evidence.filter(function (e) { return e.match === "match"; });
      var entry = {
        serial: s, type: c.type, source: c.source, name: c.name, formation: spec,
        parent: c.parent || null, parentBasis: c.parentBasis || "",
        unitBound: bound, held: heldWells.length > 0, evidence: evidence,
        unresolved: evidence.some(function (e) { return e.match === "unresolved"; }),
        feature: f,
        shutin: function () {
          if (!bbox) return [];
          return hitsInside(prep.shutinIdx, f.geometry, bbox).filter(function (w) {
            return test(c, f, spec, bound, w).match === "match";
          });
        }
      };
      result.cases.set(s, entry);
      if (!entry.held) return;
      if (c.type === "OTHER") return;
      if (c.type === "UNIT" && options.noDirectUnits) return;
      if (c.source !== "ONRR" && options.noOverlap) return;
      c.leases.forEach(function (l) {
        var list = result.leaseHeld.get(l[0]);
        if (!list) { list = []; result.leaseHeld.set(l[0], list); }
        list.push({
          reason: c.source === "ONRR" ? "AGREEMENT HELD" : "AGREEMENT HELD (OVERLAP FALLBACK)",
          agreement: s, type: c.type, name: c.name, source: c.source,
          formation: spec.raw, formationSource: spec.source,
          csvLine: l[1], leaseAgency: l[2], subdivision: l[3],
          overlap: l.length > 4 ? l[4] : null,
          well: heldWells[0]
        });
      });
    });
    return result;
  }

  function indexFormationWells(d) {
    var out = new Map();
    if (!d || isCompactBottoms(d)) return out;
    Object.keys(d).forEach(function (key) {
      var e = d[key];
      if (!e) return;
      var flag = directionOf(e);
      var points = [];
      (e.bottomHoleRecords || []).forEach(function (r) {
        if (r && usableLatLng(r.latitude, r.longitude))
          points.push({ lng: r.longitude, lat: r.latitude, pool: r.pool_idn == null ? null : String(r.pool_idn) });
      });
      var primary = e.sourceFields && e.sourceFields.pool_idn != null ? String(e.sourceFields.pool_idn) : null;
      if (e.bottomHole && usableLatLng(e.bottomHole.latitude, e.bottomHole.longitude)) {
        var exists = points.some(function (p) {
          return p.lng === e.bottomHole.longitude && p.lat === e.bottomHole.latitude;
        });
        if (!exists) points.push({ lng: e.bottomHole.longitude, lat: e.bottomHole.latitude, pool: primary });
      }
      out.set(digits(key), { lateral: flag === "H" || flag === "D", primary: primary, points: points });
    });
    return out;
  }

  function analyzeFeatures(features, prep, standing, opts) {
    opts = opts || {};
    var holding = prep.holding || null;
    var removedByAgreement = [];
    var today = opts.today || new Date();
    var rows = [];
    var considered = 0;
    var excludedDisposition = 0;
    var categoryTotal = 0;
    var taOnlyN = 0, shutN = 0, noCapN = 0, pastN = 0, opN = 0;
    for (var i = 0; i < features.length; i++) {
      var f = features[i];
      if (opts.predicate && !opts.predicate(f)) continue;
      categoryTotal++;
      if (!opts.allDispositions && !isAuthorized(f)) { excludedDisposition++; continue; }
      considered++;
      var geom = f.geometry;
      var bbox = geomBBox(geom);
      var heldCase = holding && !opts.leases ? holding.cases.get(holdingSerial(f)) : null;
      var formationTest = !!(holding && !opts.leases && (opts.agreements || opts.pas));
      if (formationTest && !heldCase)
        throw new Error("Holding result missing for " + holdingSerial(f));
      if (formationTest) {
        if (heldCase.held) continue;
      } else if (bbox && hitsInside(prep.producingIdx, geom, bbox).length) continue;
      if (holding && opts.leases && holding.leaseHeld.has(holdingSerial(f))) {
        var associations = holding.leaseHeld.get(holdingSerial(f)).slice().sort(function (a, b) {
          return (a.source === "ONRR" ? 0 : 1) - (b.source === "ONRR" ? 0 : 1);
        });
        removedByAgreement.push({
          serial: holdingSerial(f), name: f.properties.name || "",
          reason: associations[0].reason, associations: associations
        });
        continue;
      }
      var activeHits = bbox ? hitsInside(prep.activeIdx, geom, bbox) : [];
      var shutHits = bbox ? hitsInside(prep.shutinIdx, geom, bbox) : [];
      if (formationTest) shutHits = heldCase.shutin();
      var taHits = bbox ? hitsInside(prep.taIdx, geom, bbox) : [];
      var reason = shutHits.length ? "SHUT-IN ONLY" : "NO CAPABLE WELL";
      var taOnly = activeHits.length === 0 && taHits.length > 0;
      if (taOnly) taOnlyN++;
      if (reason === "SHUT-IN ONLY") shutN++; else noCapN++;
      var props = f.properties || {};
      var term = opts.leases ? termFlag(props, today) : { past: false, basis: "" };
      if (term.past) pastN++;
      var opFlag = bbox ? operatorFlag(prep, geom, bbox, standing) : false;
      if (opFlag) opN++;
      var idle = bbox ? idleDetail(prep, geom, bbox, today) : { idle: [], idleCount: 0, longestIdle: null };
      rows.push({
        serial: props.nr == null ? "" : String(props.nr),
        associationSource: formationTest ? heldCase.source : "",
        formationStatus: formationTest ?
          (!usableFormation(heldCase.formation) ? "UNRESOLVED FORMATION" :
            heldCase.unresolved ? "UNRESOLVED WELL OR UNIT FORMATION" : "") : "",
        name: props.name == null ? "" : String(props.name),
        disp: props.disp == null ? "" : String(props.disp),
        acres: props.acres == null ? "" : props.acres,
        prdcng: props.prdcng == null ? "" : String(props.prdcng),
        taOnly: taOnly,
        reason: reason,
        pastPrimary: !!term.past,
        termBasis: term.basis,
        operatorFlag: opFlag,
        idle: idle.idle,
        idleCount: idle.idleCount,
        longestIdle: idle.longestIdle,
        feature: f
      });
    }
    rows.sort(function (a, b) {
      if (opts.leases && a.pastPrimary !== b.pastPrimary) return a.pastPrimary ? -1 : 1;
      if (a.serial < b.serial) return -1;
      if (a.serial > b.serial) return 1;
      return 0;
    });
    return {
      rows: rows,
      considered: considered,
      categoryTotal: categoryTotal,
      excludedDisposition: excludedDisposition,
      authorizedOnly: !opts.allDispositions,
      listed: rows.length,
      taOnly: taOnlyN,
      shutInOnly: shutN,
      noCapable: noCapN,
      pastPrimary: pastN,
      operatorFlag: opN,
      agreementHeld: removedByAgreement,
      agreementHeldOnrr: removedByAgreement.filter(function (x) { return x.associations[0].source === "ONRR"; }).length,
      agreementHeldFallback: removedByAgreement.filter(function (x) { return x.associations[0].source !== "ONRR"; }).length
    };
  }

  function csvEscape(v) {
    var s = v == null ? "" : String(v);
    if (/[",\n\r]/.test(s)) return '"' + s.replace(/"/g, '""') + '"';
    return s;
  }

  function toCsv(rows) {
    var lines = ["serial,name,disp,acres,prdcng,ta_only,reason,past_primary_term,term_basis,operator_inactive_well_review,idle_api,idle_name,idle_status,last_producing_month,days_idle"];
    rows.forEach(function (r) {
      var base = [
        r.serial, r.name, r.disp, r.acres, r.prdcng, r.taOnly ? "yes" : "no",
        r.reason, r.pastPrimary ? "yes" : "no", r.termBasis || "", r.operatorFlag ? "yes" : "no"
      ];
      if (!r.idle.length) {
        lines.push(base.concat(["", "", "", "", ""]).map(csvEscape).join(","));
      } else {
        r.idle.forEach(function (w) {
          lines.push(base.concat([w.api, w.name, w.status, w.last, w.days == null ? "" : w.days]).map(csvEscape).join(","));
        });
      }
    });
    return lines.join("\r\n") + "\r\n";
  }

  function downloadText(text, filename) {
    var blob = new Blob([text], { type: "text/csv;charset=utf-8" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 0);
  }

  function clearHighlight() {
    var m = getMap();
    if (state.highlight && m) m.removeLayer(state.highlight);
    state.highlight = null;
  }
  function highlightFeature(feature) {
    var m = getMap();
    var Lf = getL();
    if (!m || !Lf || !feature) return;
    if (!m.getPane("nmNoCapPane")) {
      m.createPane("nmNoCapPane");
      m.getPane("nmNoCapPane").style.zIndex = "650";
      m.getPane("nmNoCapPane").style.pointerEvents = "none";
    }
    clearHighlight();
    state.highlight = Lf.geoJSON(feature, {
      pane: "nmNoCapPane",
      style: { color: "#d0006f", weight: 4, opacity: 1, fillColor: "#ff4fa3", fillOpacity: 0.28 }
    }).addTo(m);
    try {
      var b = state.highlight.getBounds();
      if (b && b.isValid()) m.fitBounds(b, { padding: [28, 28], maxZoom: 14 });
    } catch (e) {}
  }

  function el(tag, attrs, text) {
    var n = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (k) {
      if (k === "class") n.className = attrs[k];
      else n.setAttribute(k, attrs[k]);
    });
    if (text != null) n.textContent = text;
    return n;
  }

  function injectStyle() {
    if (document.getElementById("nocap-style")) return;
    var s = document.createElement("style");
    s.id = "nocap-style";
    s.textContent =
      "#nocap-panel{position:fixed;z-index:1200;left:12px;bottom:28px;width:460px;max-width:calc(100vw - 24px);background:#fff;border:1px solid #c9c1b2;border-radius:6px;box-shadow:0 3px 14px #17364a55;font:12px/1.35 system-ui,Segoe UI,sans-serif;color:#1c2830;display:flex;flex-direction:column;max-height:min(68vh,620px)}" +
      "#nocap-panel .nocap-head{display:flex;align-items:center;gap:6px;cursor:move;user-select:none;touch-action:none;background:#1f4a5e;color:#fff;font:600 12px system-ui;padding:5px 8px;border-radius:6px 6px 0 0}" +
      "#nocap-panel .nocap-head button{margin-left:auto;cursor:pointer;border:0;background:transparent;color:#fff;font-size:14px;line-height:1}" +
      "#nocap-panel .nocap-body{padding:8px;overflow:auto}" +
      "#nocap-panel .nocap-actions{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:6px}" +
      "#nocap-panel button.nocap-btn{cursor:pointer;border:1px solid #1f4a5e;background:#f4f7f8;color:#1f4a5e;border-radius:4px;padding:4px 7px;font:600 11.5px system-ui}" +
      "#nocap-panel button:disabled{opacity:.55;cursor:default}" +
      "#nocap-status{margin:4px 0 6px}" +
      "#nocap-list{list-style:none;margin:0;padding:0}" +
      "#nocap-list li{border-top:1px solid #ece7dc;padding:5px 4px}" +
      "#nocap-list li.nocap-case{cursor:pointer}" +
      "#nocap-list li.nocap-case:hover{background:#f6f1e7}" +
      "#nocap-list .nocap-serial{font-weight:700}" +
      "#nocap-list .nocap-tag{display:inline-block;margin-left:6px;padding:0 5px;border-radius:8px;background:#f3d7a1;color:#6a4300;font-weight:700;font-size:10.5px}" +
      "#nocap-list .nocap-bad{background:#f4c7c3;color:#7a1f1f}" +
      "#nocap-list .nocap-meta{color:#445;margin-top:1px}" +
      "#nocap-foot{margin-top:8px;color:#445;font-size:11px}" +
      "#nocap-panel details{margin-top:3px}" +
      "#nocap-panel table{border-collapse:collapse;width:100%;margin-top:3px}" +
      "#nocap-panel th,#nocap-panel td{border-top:1px solid #eee;text-align:left;padding:2px 4px;font-weight:400}" +
      "#nocap-panel th{font-weight:700}" +
      "#nocap-panel.nocap-standing-wide{width:1000px;max-width:calc(100vw - 24px)}" +
      "#nocap-list .nocap-standing-scroll{max-width:100%;overflow-x:auto}" +
      "#nocap-chips{display:flex;flex-wrap:wrap;gap:5px;margin:0 0 6px}" +
      "#nocap-panel button.nocap-chip{cursor:pointer;border:1px solid #b7c4c8;background:#fff;color:#1f4a5e;border-radius:12px;padding:2px 8px;font:600 11px system-ui}" +
      "#nocap-panel button.nocap-chip-on{background:#1f4a5e;color:#fff;border-color:#1f4a5e}" +
      "#nocap-more{margin-top:6px}" +
      "#nocap-list table.nocap-idle-table td,#nocap-list table.nocap-idle-table th{white-space:nowrap}" +
      "#nocap-list tr.nocap-case{cursor:pointer}" +
      "#nocap-list tr.nocap-case:hover{background:#f6f1e7}";
    document.head.appendChild(s);
  }

  function makeDraggable(panel, handle) {
    var drag = null;
    handle.addEventListener("pointerdown", function (e) {
      if (e.button !== 0) return;
      if (e.target && e.target.closest && e.target.closest("button")) return;
      var rect = panel.getBoundingClientRect();
      drag = { id: e.pointerId, dx: e.clientX - rect.left, dy: e.clientY - rect.top };
      handle.setPointerCapture(e.pointerId);
      e.preventDefault();
    });
    handle.addEventListener("pointermove", function (e) {
      if (!drag || drag.id !== e.pointerId) return;
      panel.style.left = Math.max(0, Math.min(window.innerWidth - 40, e.clientX - drag.dx)) + "px";
      panel.style.top = Math.max(0, Math.min(window.innerHeight - 24, e.clientY - drag.dy)) + "px";
      panel.style.bottom = "auto";
    });
    function end(e) { if (drag && drag.id === e.pointerId) drag = null; }
    handle.addEventListener("pointerup", end);
    handle.addEventListener("pointercancel", end);
  }

  function setBusy(busy, text) {
    var panel = state.panel;
    if (!panel) return;
    panel.querySelectorAll("button[data-nocap-run]").forEach(function (b) { b.disabled = busy; });
    if (text != null) panel.querySelector("#nocap-status").textContent = text;
  }

  function footerText(prep) {
    return "Idle-well basis: dataset last full month " + prep.lastFullMonth +
      ". Days idle are calendar days from the end of each well's last producing month to today. " +
      (prep.bottomsReady ? "Case tests (Dec 29 take-point ruling): vertical wells, and wells with no direction flag, use the surface point or the recorded bottom hole. " +
        "Horizontal and directional wells do not use the surface hole; they count only when a recorded bottom hole point is inside the case (bottom hole points only). " +
        "The bottom hole is the toe end of the well, not a surveyed take point; true take points are not in the map data. " +
        prep.bottomCount.toLocaleString("en-US") + " wells have a usable bottom hole" +
        (prep.geomStats ? "; " + prep.geomStats.lateralNoBottom.toLocaleString("en-US") + " horizontal/directional wells have none and cannot hold a case" : "") +
        ". " : "") +
      (prep.holding ? "AGREEMENT HELD is based on the ONRR lease-to-agreement cross-reference (Cross-Reference Lease to Agreement Number): an active ONRR commitment to a held agreement or participating area holds that lease. " +
        "Only Authorized agreements and participating areas absent from the ONRR extract use overlap fallback (at least 98% of the lease area inside the case); those are overlap fallback, not ONRR records. " +
        "CAs, units and participating areas require production matching their formation (ONRR PA/Form Name where available, otherwise the map formation); participating areas must also be within their unit's formations. " +
        "Unresolved formations do not count as a match. Direct holding of a lease is not formation specific. " : "") +
      "Operator standing is computed from this map's OCD data under the amended 19.15.5.9(A)(4) inactive-well test (effective September 22, 2026); OCD's records are official. " +
      "It cannot see agreed compliance orders or final orders (wells under an order do not count against an operator at OCD), injection activity, beneficial-use determinations, every requirement of 19.15.25.8 NMAC, financial-assurance prongs, or case-by-case transport-termination orders. OCD's permitting system is the official record. Data basis: production axis last full month " +
      prep.lastFullMonth + "." +
      (function () {
        var meta = (prep.holding && prep.holding.data) || (typeof window !== "undefined" ? window.NM_ONRR_HOLDING : null);
        if (!meta || !meta.xrefUpdated) return "";
        var label = meta.xrefUpdatedSource === "refresh date" ? "refresh date " : "XREF updated ";
        return " ONRR association data vintage: " + label + meta.xrefUpdated + ".";
      })();
  }

  function renderCaseList(category, result, prep) {
    var panel = state.panel;
    clearIdleChrome();
    var list = panel.querySelector("#nocap-list");
    list.textContent = "";
    state.current = { kind: "cases", category: category, rows: result.rows };
    panel.querySelector("#nocap-csv").disabled = result.rows.length === 0;
    var label = category === "leases" ? "leases" : category === "cas" ? "CAs" : "PAs";
    panel.querySelector("#nocap-status").textContent =
      result.listed + " " + label + " with no actually-producing well (of " + result.considered + " checked). " +
      (result.authorizedOnly ? "Authorized cases only; " + result.excludedDisposition + " non-Authorized cases excluded. " : "") +
      "SHUT-IN ONLY: " + result.shutInOnly + ". NO CAPABLE WELL: " + result.noCapable +
      ". TA-only: " + result.taOnly +
      (category === "leases" ? ". Past primary term: " + result.pastPrimary + "." : ".") +
      (category === "leases" && prep.holding ? " AGREEMENT HELD: " + result.agreementHeldOnrr +
        " removed by ONRR; " + result.agreementHeldFallback + " removed by overlap fallback." : "");
    var frag = document.createDocumentFragment();
    result.rows.forEach(function (row) {
      var li = el("li", { class: "nocap-case" });
      var top = el("div");
      top.appendChild(el("span", { class: "nocap-serial" }, row.serial || "(no serial)"));
      if (row.name) top.appendChild(document.createTextNode("  " + row.name));
      top.appendChild(el("span", { class: "nocap-tag" }, row.reason));
      if (row.taOnly) top.appendChild(el("span", { class: "nocap-tag" }, "TA-only"));
      if (row.pastPrimary) top.appendChild(el("span", { class: "nocap-tag" }, "PAST PRIMARY TERM · " + row.termBasis));
      if (row.operatorFlag) top.appendChild(el("span", { class: "nocap-tag nocap-bad" }, "OPERATOR INACTIVE-WELL REVIEW"));
      if (row.associationSource === "OVERLAP FALLBACK") top.appendChild(el("span", { class: "nocap-tag" }, "OVERLAP FALLBACK"));
      if (row.formationStatus) top.appendChild(el("span", { class: "nocap-tag" }, row.formationStatus));
      li.appendChild(top);
      li.appendChild(el("div", { class: "nocap-meta" },
        "Disposition: " + (row.disp || "—") +
        " · Acres: " + (row.acres === "" ? "—" : row.acres) +
        " · MLRS: " + (row.prdcng || "—") +
        " · Idle wells: " + row.idleCount +
        (row.longestIdle == null ? "" : " · longest idle " + row.longestIdle + " days")));
      var det = el("details");
      det.appendChild(el("summary", null, "Idle wells (" + row.idleCount + ")"));
      det.addEventListener("click", function (e) { e.stopPropagation(); });
      if (!row.idle.length) det.appendChild(el("div", null, "No idle wells inside this case."));
      else {
        var table = el("table");
        var hr = el("tr");
        ["API", "Name", "Status", "Last producing month", "Days idle"].forEach(function (h) { hr.appendChild(el("th", null, h)); });
        table.appendChild(hr);
        row.idle.forEach(function (w) {
          var tr = el("tr");
          [w.api, w.name, w.status, w.last, w.days == null ? "" : String(w.days)].forEach(function (v) { tr.appendChild(el("td", null, v)); });
          table.appendChild(tr);
        });
        det.appendChild(table);
      }
      li.appendChild(det);
      li.addEventListener("click", function () { highlightFeature(row.feature); });
      frag.appendChild(li);
    });
    list.appendChild(frag);
    panel.querySelector("#nocap-foot").textContent = footerText(prep);
  }

  function pct(o) { return (o.share * 100).toFixed(1) + "%"; }

  function operatorTable(title, rows) {
    var wrap = el("div");
    wrap.appendChild(el("div", { class: "nocap-serial" }, title + " (" + rows.length + ")"));
    var table = el("table");
    var hr = el("tr");
    ["Operator", "Wells operated", "Producing", "Shut-in", "Old: counted (15+ months)", "Old allowance", "Old-rule verdict",
      "Amended: counted (14+ months)", "Share of all wells", "Amended-rule data screen"].forEach(function (h) {
      hr.appendChild(el("th", null, h));
    });
    table.appendChild(hr);
    rows.forEach(function (o) {
      var tr = el("tr");
      [o.operator, o.wells, o.producing, o.shutin, o.oldAgainst, o.allowance, o.oldVerdict,
        o.against, pct(o), o.verdict].forEach(function (v) {
        tr.appendChild(el("td", null, String(v)));
      });
      table.appendChild(tr);
    });
    var scroll = el("div", { class: "nocap-standing-scroll" });
    scroll.appendChild(table);
    wrap.appendChild(scroll);
    return wrap;
  }

  function renderStanding(standing, prep) {
    var panel = state.panel;
    clearIdleChrome();
    var list = panel.querySelector("#nocap-list");
    list.textContent = "";
    state.current = { kind: "standing", standing: standing };
    panel.querySelector("#nocap-csv").disabled = false;
    var sm = standing.summary;
    panel.querySelector("#nocap-status").textContent =
      "Old rule (15+ months, allowance table): " + sm.oldBad + " not in good standing; " + sm.oldGood +
      " in good standing; " + sm.oldWells + " counted wells. " +
      "Amended rule (14+ months, no numeric allowance): " + standing.bad.length +
      " operators with one or more counted inactive wells; " + standing.good.length +
      " operators with none found; " + sm.amendedWells + " counted wells. Operators checked: " + standing.operators + ".";
    list.appendChild(el("div", { class: "nocap-meta", id: "nocap-standing-note" },
      "Under 19.15.5.9(A)(4) NMAC as amended September 22, 2026, the operator must currently meet 19.15.25.8 NMAC or be under an agreed compliance or final order with a schedule. " +
      "The amended figures are a data screen, not an official compliance verdict. Operators are OCD-recorded operators. Share uses all wells operated in this map data, including plugged wells. " +
      "Counted wells exclude plugged wells and plain Temporary Abandonment; expired Temporary Abandonment counts. " +
      "The panel does not cross-check OCD's daily Inactive Well List. Computed from data; OCD's records are official."));
    list.appendChild(operatorTable("Amended rule - has 14-month inactive wells (review)", standing.bad));
    list.appendChild(operatorTable("Amended rule - no 14-month inactive wells found", standing.good));
    panel.classList.add("nocap-standing-wide");
    panel.querySelector("#nocap-foot").textContent = footerText(prep);
  }

  function standingCsv(standing) {
    var lines = ["list,operator,wells_operated,producing,shut_in,counted_against_14_months,share_of_all_wells,amended_rule_data_screen,old_counted_against_15_months,old_allowance,old_rule_verdict"];
    function add(listName, rows) {
      rows.forEach(function (o) {
        lines.push([listName, o.operator, o.wells, o.producing, o.shutin, o.against, pct(o), o.verdict, o.oldAgainst, o.allowance, o.oldVerdict].map(csvEscape).join(","));
      });
    }
    add("amended_has_counted_inactive_wells", standing.bad);
    add("amended_no_counted_inactive_wells_found", standing.good);
    return lines.join("\r\n") + "\r\n";
  }

  function yieldPaint() { return new Promise(function (resolve) { setTimeout(resolve, 0); }); }

  async function ensurePrepared() {
    var wells = await ensureGlobal("NM_WELLS_POINTS", "data/wells-points.js");
    var idle = await ensureGlobal("NM_IDLE_WELLS", "data/idle-wells.js");
    if (!state.prep) {
      state.prep = prepare(wells, idle);
      state.standing = computeStanding(wells, state.prep);
    }
    return state.prep;
  }

  async function ensureBottomPrepared() {
    await ensurePrepared();
    if (state.prep.bottomsReady) return state.prep;
    if (!state.bottomPromise) {
      state.bottomPromise = (async function () {
        var d = root.NM_BOTTOM_HOLES;
        if (!d) {
          d = await ensureGlobal("NM_BOTTOM_HOLES", "data/bottom-holes.js");
        } else if (isCompactBottoms(d)) {
          // Prefer the more complete dataset and preserve the other map layer's global.
          var previous = d;
          var loader = (typeof loadScript === "function") ? loadScript : loadScriptOnce;
          try {
            await loader("data/bottom-holes.js");
            d = root.NM_BOTTOM_HOLES;
          } finally {
            root.NM_BOTTOM_HOLES = previous;
          }
          if (!d || d === previous || isCompactBottoms(d)) throw new Error("data/bottom-holes.js did not provide bottom-hole data");
        }
        state.prep = prepare(state.prep.wells, {
          wells: state.prep.idleWells,
          last_full_month: state.prep.lastFullMonth
        }, d);
        return state.prep;
      })();
    }
    try { return await state.bottomPromise; }
    catch (e) { state.bottomPromise = null; throw e; }
  }

  async function ensureHolding(prep) {
    if (prep.holding) return prep;
    var holdingData = await ensureGlobal("NM_ONRR_HOLDING", "data/onrr-holding.js");
    var allAgreements = await ensureGlobal("NM_AGREEMENTS", "data/agreements.js");
    var allPas = await ensureGlobal("NM_PARTICIPATING", "data/participating.js");
    if (!prep.holding) prep.holding = buildHolding(prep, holdingData, allAgreements.features || [], allPas.features || []);
    return prep;
  }

  async function runCategory(category) {
    setBusy(true, "Working…");
    await yieldPaint();
    try {
      var prep = await ensurePrepared();
      try { await ensureGlobal("NM_ONRR_HOLDING", "data/onrr-holding.js"); } catch (e) {}
      if (category === "idleRank") {
        state.idleRank = rankIdleWells(prep.wells, { wells: prep.idleWells }, new Date());
        var ranked = renderIdleRank(prep, "all", IDLE_PAGE);
        setBusy(false);
        return ranked;
      }
      if (category === "standing") {
        renderStanding(state.standing, prep);
        setBusy(false);
        return state.standing;
      }
      prep = await ensureBottomPrepared();
      prep = await ensureHolding(prep);
      if (category === "pas") {
        var paData = null;
        try { paData = await ensureGlobal("NM_PARTICIPATING", "data/participating.js"); }
        catch (e) { paData = null; }
        var paFeats = paData && paData.features ? paData.features : [];
        if (!paFeats.length) {
          var panel = state.panel;
          clearIdleChrome();
          panel.querySelector("#nocap-list").textContent = "";
          panel.querySelector("#nocap-status").textContent = "0 — this build's data has no participating-area features. A PA data pull is needed.";
          panel.querySelector("#nocap-csv").disabled = true;
          state.current = { kind: "cases", category: "pas", rows: [] };
          setBusy(false);
          return { listed: 0, considered: 0, taOnly: 0, missing: true, rows: [] };
        }
        var paResult = analyzeFeatures(paFeats, prep, state.standing, { leases: false, pas: true });
        renderCaseList("pas", paResult, prep);
        setBusy(false);
        return paResult;
      }
      if (category === "leases") {
        var leases = await ensureGlobal("NM_LEASES", "data/leases.js");
        var leaseResult = analyzeFeatures(leases.features || [], prep, state.standing, { leases: true });
        renderCaseList("leases", leaseResult, prep);
        setBusy(false);
        return leaseResult;
      }
      var agreements = await ensureGlobal("NM_AGREEMENTS", "data/agreements.js");
      var caResult = analyzeFeatures(agreements.features || [], prep, state.standing, { predicate: isCA, leases: false, agreements: true });
      renderCaseList("cas", caResult, prep);
      setBusy(false);
      return caResult;
    } catch (err) {
      setBusy(false, "Could not run the check: " + (err && err.message ? err.message : err));
      throw err;
    }
  }

  function statusBucket(status) {
    var s = String(status || "");
    if (s === "Active") return "active";
    if (s === "Temporary Abandonment") return "ta";
    if (s === "Temporary Abandonment (expired)") return "ta-expired";
    if (s.indexOf("Plugged") !== -1) return "plugged";
    return "other";
  }

  function rankIdleWells(wells, idleSrc, today) {
    var idleWells = (idleSrc && idleSrc.wells) || {};
    var byApi = new Map();
    for (var i = 0; i < wells.length; i++) {
      var w = wells[i];
      byApi.set(digits(w[2]), w);
    }
    var rows = [];
    Object.keys(idleWells).forEach(function (api) {
      var rec = idleWells[api] || {};
      var key = digits(api);
      var pt = byApi.get(key);
      var status = pt ? (pt[5] == null ? "" : String(pt[5])) : (rec.status == null ? "" : String(rec.status));
      var county = rec.county || (pt && pt[7] != null ? String(pt[7]) : "");
      var lng = pt ? Number(pt[0]) : NaN;
      var lat = pt ? Number(pt[1]) : NaN;
      rows.push({
        api: key,
        name: pt && pt[3] != null ? String(pt[3]) : "",
        operator: pt ? recordedOperator(pt) : "",
        status: status,
        county: county,
        last: rec.last || "",
        months: rec.months == null ? "" : rec.months,
        days: daysIdle(rec.last, today),
        lng: isFinite(lng) ? lng : null,
        lat: isFinite(lat) ? lat : null,
        matched: !!pt,
        bucket: statusBucket(status)
      });
    });
    rows.sort(function (a, b) {
      var da = a.days == null ? -1 : a.days;
      var db = b.days == null ? -1 : b.days;
      if (db !== da) return db - da;
      if (a.api < b.api) return -1;
      if (a.api > b.api) return 1;
      return 0;
    });
    rows.forEach(function (row, i) { row.rank = i + 1; });
    return rows;
  }

  function filterIdleRank(rows, bucket) {
    if (!bucket || bucket === "all") return rows.slice();
    return rows.filter(function (r) { return r.bucket === bucket; });
  }

  function idleRankCsv(rows) {
    var lines = ["rank,api,well_name,operator,status,county,last_producing_month,months_idle,days_idle"];
    rows.forEach(function (r) {
      lines.push([
        r.rank, r.api, r.name, r.operator, r.status, r.county, r.last, r.months,
        r.days == null ? "" : r.days
      ].map(csvEscape).join(","));
    });
    return lines.join("\n");
  }

  function highlightWell(row) {
    var m = getMap();
    var Lf = getL();
    if (!m || !Lf || !row || row.lat == null || row.lng == null) return;
    if (!m.getPane("nmNoCapPane")) {
      m.createPane("nmNoCapPane");
      m.getPane("nmNoCapPane").style.zIndex = "650";
      m.getPane("nmNoCapPane").style.pointerEvents = "none";
    }
    clearHighlight();
    state.highlight = Lf.circleMarker([row.lat, row.lng], {
      pane: "nmNoCapPane",
      radius: 11,
      color: "#d0006f",
      weight: 4,
      opacity: 1,
      fillColor: "#ff4fa3",
      fillOpacity: 0.55
    }).addTo(m);
    try { m.setView([row.lat, row.lng], Math.max(m.getZoom() || 0, 14)); } catch (e) {}
  }

  function clearIdleChrome() {
    var panel = state.panel;
    if (!panel) return;
    panel.classList.remove("nocap-standing-wide");
    var chips = panel.querySelector("#nocap-chips");
    if (chips) chips.textContent = "";
    var more = panel.querySelector("#nocap-more");
    if (more) more.hidden = true;
  }

  var IDLE_PAGE = 500;
  var IDLE_CHIPS = [
    ["all", "All"],
    ["active", "Active"],
    ["ta", "Temporary Abandonment"],
    ["ta-expired", "TA expired"],
    ["plugged", "Plugged"],
    ["other", "other"]
  ];

  function idleCounts(rows) {
    var c = { all: rows.length, active: 0, ta: 0, "ta-expired": 0, plugged: 0, other: 0 };
    rows.forEach(function (r) { c[r.bucket] = (c[r.bucket] || 0) + 1; });
    return c;
  }

  function renderIdleRank(prep, bucket, shown) {
    var panel = state.panel;
    var list = panel.querySelector("#nocap-list");
    var chips = panel.querySelector("#nocap-chips");
    var more = panel.querySelector("#nocap-more");
    bucket = bucket || "all";
    if (!state.idleRank) state.idleRank = rankIdleWells(prep.wells, { wells: prep.idleWells }, new Date());
    var all = state.idleRank;
    var filtered = filterIdleRank(all, bucket);
    shown = Math.min(filtered.length, shown || IDLE_PAGE);
    state.current = { kind: "idleRank", bucket: bucket, rows: filtered, shown: shown, all: all };
    panel.querySelector("#nocap-csv").disabled = filtered.length === 0;
    var counts = idleCounts(all);
    var longest = all.length ? all[0] : null;
    panel.querySelector("#nocap-status").textContent =
      filtered.length.toLocaleString("en-US") + " idle wells" +
      (bucket === "all" ? "" : " in this status filter") +
      " of " + all.length.toLocaleString("en-US") +
      ", longest idle first" +
      (longest && longest.days != null ? ". Most idle: " + longest.days.toLocaleString("en-US") + " days, last produced " + longest.last + "." : ".");

    chips.textContent = "";
    IDLE_CHIPS.forEach(function (pair) {
      var b = el("button", {
        type: "button",
        class: "nocap-chip" + (pair[0] === bucket ? " nocap-chip-on" : ""),
        "data-nocap-chip": pair[0]
      }, pair[1] + " (" + counts[pair[0]].toLocaleString("en-US") + ")");
      b.addEventListener("click", function () { renderIdleRank(prep, pair[0], IDLE_PAGE); });
      chips.appendChild(b);
    });

    list.textContent = "";
    var table = el("table", { class: "nocap-idle-table" });
    var hr = el("tr");
    ["Rank", "API", "Well name", "Operator", "Status", "County", "Last producing month", "Days idle"].forEach(function (h) {
      hr.appendChild(el("th", null, h));
    });
    table.appendChild(hr);
    var tbody = el("tbody");
    table.appendChild(tbody);
    function addRows(from, to) {
      for (var i = from; i < to; i++) {
        var row = filtered[i];
        var tr = el("tr", { class: "nocap-case" });
        [row.rank, row.api, row.name, row.operator, row.status, row.county, row.last, row.days == null ? "" : row.days].forEach(function (v) {
          tr.appendChild(el("td", null, String(v)));
        });
        (function (picked) {
          tr.addEventListener("click", function () { highlightWell(picked); });
        })(row);
        tbody.appendChild(tr);
      }
    }
    addRows(0, shown);
    list.appendChild(table);

    function syncMore() {
      if (shown >= filtered.length) {
        more.hidden = true;
        more.textContent = "";
      } else {
        more.hidden = false;
        more.textContent = "Show more (showing " + shown.toLocaleString("en-US") + " of " + filtered.length.toLocaleString("en-US") + ")";
      }
    }
    more.onclick = function () {
      var next = Math.min(filtered.length, shown + IDLE_PAGE);
      addRows(shown, next);
      shown = next;
      state.current.shown = shown;
      syncMore();
    };
    syncMore();
    panel.querySelector("#nocap-foot").textContent = footerText(prep);
    return { all: all, filtered: filtered, shown: shown, counts: counts };
  }

  function mount() {
    if (state.panel) return state.panel;
    injectStyle();
    var panel = el("div", { id: "nocap-panel" });
    var head = el("div", { class: "nocap-head" });
    head.appendChild(el("span", null, "No producing-capable well"));
    var close = el("button", { type: "button", title: "Hide panel" }, "×");
    close.addEventListener("click", function () { panel.style.display = "none"; });
    head.appendChild(close);
    panel.appendChild(head);
    var body = el("div", { class: "nocap-body" });
    var actions = el("div", { class: "nocap-actions" });
    [
      ["leases", "Leases — no capable well"],
      ["cas", "CAs — no capable well"],
      ["pas", "PAs — no capable well"],
      ["standing", "Operator standing"],
      ["idleRank", "Idle wells - ranked"]
    ].forEach(function (pair) {
      var b = el("button", { type: "button", class: "nocap-btn", "data-nocap-run": pair[0] }, pair[1]);
      b.addEventListener("click", function () { runCategory(pair[0]); });
      actions.appendChild(b);
    });
    var csv = el("button", { type: "button", class: "nocap-btn", id: "nocap-csv" }, "Download CSV");
    csv.disabled = true;
    csv.addEventListener("click", function () {
      if (!state.current) return;
      if (state.current.kind === "standing") downloadText(standingCsv(state.current.standing), "operator-standing.csv");
      else if (state.current.kind === "idleRank") downloadText(idleRankCsv(state.current.rows), "idle-wells-ranked.csv");
      else if (state.current.rows && state.current.rows.length) downloadText(toCsv(state.current.rows), "no-capable-well-" + state.current.category + ".csv");
    });
    actions.appendChild(csv);
    body.appendChild(actions);
    body.appendChild(el("div", { id: "nocap-status" }, "Choose a category. The check uses well status and idle-well data, not the layers that are switched on."));
    body.appendChild(el("div", { id: "nocap-chips" }));
    body.appendChild(el("ul", { id: "nocap-list" }));
    var more = el("button", { type: "button", class: "nocap-btn", id: "nocap-more" }, "Show more");
    more.hidden = true;
    body.appendChild(more);
    body.appendChild(el("div", { id: "nocap-foot" }));
    panel.appendChild(body);
    document.body.appendChild(panel);
    makeDraggable(panel, head);
    state.panel = panel;
    return panel;
  }

  root.NMNoCapableWell = {
    mount: mount,
    run: runCategory,
    analyzeFeatures: analyzeFeatures,
    prepare: prepare,
    computeStanding: computeStanding,
    isAuthorized: isAuthorized,
    geometryContains: geometryContains,
    segmentHitsGeometry: segmentHitsGeometry,
    indexBottoms: indexBottoms,
    daysIdle: daysIdle,
    rankIdleWells: rankIdleWells,
    filterIdleRank: filterIdleRank,
    idleRankCsv: idleRankCsv,
    statusBucket: statusBucket,
    termFlag: termFlag,
    isCA: isCA,
    toCsv: toCsv,
    buildHolding: buildHolding,
    formationMatch: formationMatch,
    footerText: footerText,
    state: state
  };

  function boot() { mount(); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})(typeof window !== "undefined" ? window : globalThis);
