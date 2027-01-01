(() => {
  "use strict";
  const version = JSON.parse(document.getElementById("lea-version").textContent);
  const all = version.sources;
  const local = location.protocol === "file:";
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  const fmt = text => text && text.includes("T") && !isNaN(Date.parse(text))
    ? new Date(text).toISOString().replace("T", " ").slice(0, 19) + " UTC" : text || "Not recorded";
  const bar = el("button", null, "mf-open");
  bar.id = "dataFreshnessLine";
  bar.type = "button";
  bar.setAttribute("aria-haspopup", "dialog");
  const barTitle = el("strong", "Data freshness");
  const barDetail = el("span", "Checking sources in the background");
  bar.append(barTitle, barDetail);
  const host = document.querySelector("#side .nm-view-switcher") || document.querySelector("#side h1");
  host.after(bar);
  bar.setAttribute("aria-label","Data freshness and source details");
  const box = el("dialog");
  box.id = "mf-panel";
  box.setAttribute("aria-labelledby", "mf-title");
  box.innerHTML = '<header><div><h2 id="mf-title">Data freshness</h2><p id="mf-summary"></p></div><button type="button" id="mf-close">Close</button></header>' +
    '<div id="mf-alert" role="status"></div><div id="mf-tools"><input type="search" placeholder="Find a source or layer" aria-label="Find a source or layer"><select aria-label="Filter by status"></select><span></span></div>' +
    '<div id="mf-scroll"><table><thead><tr><th>Source and layer</th><th>Source vintage</th><th>Last check</th><th>Result</th></tr></thead><tbody></tbody></table></div>' +
    '<footer>Each tab keeps one data version. Reload to open a verified update. Times are in UTC.</footer>';
  document.body.appendChild(box);
  const q = selector => box.querySelector(selector);
  const choices = ["All statuses", "FRESH", "UPDATED", "STALE", "UNAVAILABLE", "UNVERIFIABLE", "Checking"];
  choices.forEach(label => q("select").add(new Option(label, label)));
  bar.onclick = () => { box.showModal(); render(); };
  q("#mf-close").onclick = () => box.close();
  q("input").oninput = q("select").onchange = () => { q("#mf-scroll").scrollTop = 0; render(); };
  let feed = {}, banner = "", failed = false;
  function rowFor(s) {
    const row = feed.rows?.[s.id];
    if (row?.status === "PENDING") return {...row,status:"Checking",reason:"Staged. Waiting for all required sources."};
    if (row && choices.slice(1, 6).includes(row.status) && row.checked) return row;
    if (s.kind === "manual") return {status:"UNVERIFIABLE", reason:s.reason, checked:null};
    if (failed || feed.complete) return {status:"UNAVAILABLE", reason:banner || "No current check result."};
    return {status:"Checking", reason:"Using the installed version."};
  }
  function render() {
    const list = all.map(s => [s, rowFor(s)]);
    const counts = {};
    for (const [, r] of list) counts[r.status] = 1 + (counts[r.status] || 0);
    const warning = counts.UNVERIFIABLE ? "Warning · " + counts.UNVERIFIABLE + " sources cannot be verified" : "";
    const hint = [counts.STALE && counts.STALE + " stale", counts.UNAVAILABLE && counts.UNAVAILABLE + " unavailable",
      counts.UPDATED && counts.UPDATED + " updated", counts.Checking && counts.Checking + " checking"].filter(Boolean).join(" · ");
    const checked = feed.completed || (failed ? feed.attempted : null);
    barTitle.textContent = "Data freshness · " + (hint || warning || list.length + " sources");
    barDetail.textContent = "Production through Oct 2026 · Last check " +
      (checked ? fmt(checked) : feed.complete || failed ? "unavailable" : "in progress");
    bar.title = [warning,banner,"Open for individual source vintages and checks"].filter(Boolean).join(" · ");
    bar.classList.toggle("mf-warn", !!(warning || counts.STALE || counts.UNAVAILABLE || failed));
    if (!box.open) return;
    q("#mf-summary").textContent = (feed.direct ? "Live source comparison" : local ? "Local helper" : "Published checks") + " · " +
      choices.slice(1).filter(k => counts[k]).map(k => counts[k] + " " + k.toLowerCase()).join(" · ");
    q("#mf-alert").textContent = [warning && warning + ". Their data may be out of date.", banner].filter(Boolean).join(" ");
    q("#mf-alert").hidden = !q("#mf-alert").textContent;
    const term = q("input").value.toLowerCase().trim();
    const chosen = q("select").value;
    const rows = document.createDocumentFragment();
    let total = 0;
    for (const [s, r] of list) {
      if (chosen !== choices[0] && r.status !== chosen) continue;
      if (![s.id, s.label, ...s.layers].join(" ").toLowerCase().includes(term)) continue;
      const tr = el("tr"), source = el("td"), installed = el("td"), result = el("td");
      tr.dataset.source = s.id;
      source.append(el("strong", s.label), el("small", s.layers.join(" · ")));
      const pin = version.pins[s.id] || {};
      const vintage = pin.vintage || s.vintage || "Vintage unknown";
      if (!vintage.startsWith("Retrieved ") || !s.retrieved) installed.append(el("span", vintage));
      if (s.period && !vintage.includes(s.period)) installed.append(el("small", "Period · " + s.period));
      if (pin.retrieved || s.retrieved || !s.vintage) installed.append(el("small", "Retrieved · " + fmt(pin.retrieved || s.retrieved)));
      const stamp = el("td", r.checked ? fmt(r.checked) : "No check yet");
      if (r.signal?.modified && !/^\d{14}/.test(r.signal.modified)) stamp.append(el("small", "Source modified · " + r.signal.modified));
      result.append(el("b", r.status, "mf-badge mf-" + r.status), el("small", r.reason || ""));
      if (r.signal?.sha256 || r.signal?.idsSha256) {
        const detail = el("details");
        detail.append(el("summary", "Revision evidence"));
        if (r.signal.sha256) detail.append(el("small", "Source SHA-256 " + r.signal.sha256));
        if (r.signal.idsSha256) detail.append(el("small", "Ordered IDs " + r.signal.idsSha256));
        if (r.signal.count) detail.append(el("small", r.signal.count.toLocaleString() + " source records"));
        if (r.counts) for (const [k, n] of Object.entries(r.counts)) detail.append(el("small", k + " · " + n));
        result.append(detail);
      }
      tr.append(source, installed, stamp, result);
      rows.append(tr);
      ++total;
    }
    q("tbody").replaceChildren(rows);
    q("#mf-tools span").textContent = total + " of " + list.length;
  }
  const pause = ms => new Promise(done => setTimeout(done, ms));
  // This baseline is the ID census of the packaged ArcGIS observations, not
  // permission to mark attributes or archives current from a count or timestamp.
  const probes = {
    "wells": {
        "where": "county IN ('Lea','Eddy')",
        "url": "https://gis.emnrd.nm.gov/arcgis/rest/services/OCDView/Wells_Public/FeatureServer/0",
        "baseline": "623acba238bd267a2d1f6598df008a21ed78049f619c752a1227c5e64a996fda",
        "field": "OBJECTID",
        "stale": true
    },
    "facilities": {
        "where": "1=1",
        "url": "https://gis.emnrd.nm.gov/arcgis/rest/services/OCDView/Facilities_Public/FeatureServer/0",
        "geometry": [
            -104.85174,
            31.99749,
            -103.05262,
            33.57059
        ],
        "baseline": "616d678de170ef51962688a92de9839b6416252105d2832d3f55afd1f77f074f",
        "field": "OBJECTID",
        "stale": false
    },
    "state_leases": {
        "where": "1=1",
        "url": "https://services5.arcgis.com/f4lpEvI6fkgVYigk/arcgis/rest/services/NM_SLO_Active_Oil_and_Gas_Leases/FeatureServer/3",
        "geometry": [
            -104.85174,
            31.99749,
            -103.05262,
            33.57059
        ],
        "baseline": "cfddb9190538c88242bcb54a723d95eff9c587adea393c95b0b6240de864b5f5",
        "field": "FID",
        "stale": false
    },
    "surface_ownership": {
        "where": "1=1",
        "url": "https://gis.blm.gov/arcgis/rest/services/lands/BLM_Natl_SMA_Cached_without_PriUnk/MapServer/1",
        "geometries": [
            [
                -103.81457,
                32.00021,
                -103.05262,
                33.57059
            ],
            [
                -104.85174,
                31.99749,
                -103.72281,
                32.96543
            ]
        ],
        "baseline": "6ee280f4f7bd872be394070f236bc586f9191cddd1465a3bf21314688bbec1f2",
        "field": "OBJECTID",
        "stale": false
    },
    "ose": {
        "where": "county IN ('LE','ED')",
        "url": "https://services2.arcgis.com/qXZbWTdPDbTjl7Dy/arcgis/rest/services/Points_of_Diversion/FeatureServer/0",
        "baseline": "76c8ed79ab4ef57cb0119f0e55eca16e35ec54ca722a62ee58d5114662626d1f",
        "field": "FID",
        "stale": false
    }
};
  async function census(source) {
    const query = async params => {
      const url = new URL(source.url + "/query");
      url.search = new URLSearchParams({f:"json",where:source.where,...params});
      const response = await fetch(url, {credentials:"omit",cache:"no-store",referrerPolicy:"no-referrer",
        signal:AbortSignal.timeout(20000)});
      if (!response.ok) throw Error("Source unavailable");
      const data = await response.json();
      if (data.error || data.exceededTransferLimit) throw Error("Incomplete census");
      return data;
    };
    const parts = await Promise.all((source.geometries || [source.geometry]).map(async box => {
      const geometry = box ? {geometry:box.join(","),geometryType:"esriGeometryEnvelope",
        spatialRel:"esriSpatialRelIntersects",inSR:4326} : {};
      const [data, total] = await Promise.all([query({...geometry,returnIdsOnly:true}),query({...geometry,returnCountOnly:true})]);
      const ids = data.objectIds;
      if (data.objectIdFieldName?.toUpperCase() !== source.field.toUpperCase() ||
          !Array.isArray(ids) || !ids.length || ids.length !== total.count ||
          !ids.every(Number.isSafeInteger) || new Set(ids).size !== ids.length) throw Error("Invalid ID census");
      return ids;
    }));
    const ids = [...new Set(parts.flat())].sort((a,b)=>a-b);
    const hash = await crypto.subtle.digest("SHA-256",new TextEncoder().encode(JSON.stringify(ids)+"\n"));
    const idsSha256 = Array.from(new Uint8Array(hash),n=>n.toString(16).padStart(2,"0")).join("");
    return {count:ids.length,idsSha256};
  }
  async function directCheck(reason) {
    // A static host and a bare file cannot run the native archive validators.
    // Compare live scoped agency IDs in memory. Never install browser responses.
    banner = reason + " Live checks compare spatial IDs only. Full verification and updates require the local checker.";
    feed = {rows:{},direct:true};
    render();
    await Promise.all(Object.entries(probes).map(async ([id, source]) => {
      let row;
      try {
        const signal = await census(source);
        const baseline = version.pins[id]?.idsSha256 || source.baseline;
        const same = baseline === signal.idsSha256;
        const stale = !same || (!version.pins[id] && source.stale);
        row = {signal,status:stale ? "STALE" : "UNVERIFIABLE",reason:
          signal.count.toLocaleString() + (same ? " source IDs match the prior census. " : " source IDs. Census changed. ") +
          (stale ? "Revalidation required." : "Full attributes and joins still require verification.")};
      } catch {
        row = {status:"UNAVAILABLE",reason:"Live spatial census unavailable or incomplete."};
      }
      feed.rows[id] = {...row,checked:new Date().toISOString()};
      render();
    }));
    feed.complete = true;
    feed.completed = new Date().toISOString();
    render();
  }
  function ingest(data) {
    if (data.schema !== 1 || !data.rows || ![data.active, data.base].includes(version.id))
      throw Error("The check belongs to another map version. Reload to check this edition.");
    feed = data;
    if (data.commitError) banner = data.commitError;
    if (data.active !== version.id && data.complete && Object.values(data.rows).some(r => r.status === "UPDATED"))
      banner = "A verified version is available on reload.";
    render();
  }
  async function check() {
    let connected = false;
    try {
      if (!local) {
        // Published receipts are supplementary. Always contact the actual sources.
        const direct = directCheck("Static site.");
        try {
          const r = await fetch("mapfresh/status.json", {cache:"no-store", signal:AbortSignal.timeout(12000)});
          const published = await r.json();
          const age = Date.now() - Date.parse(published.completed);
          if (r.ok && published.schema === 1 && published.active === version.id && published.complete &&
              age >= -300000 && age < 86400000 && published.rows) {
            for (const s of all) if (!probes[s.id] && published.rows[s.id])
              feed.rows[s.id] = published.rows[s.id];
            banner += " Published checks dated " + fmt(published.completed) + ".";
          } else banner += " Published check expired or for another edition.";
        } catch { banner += " Published check unavailable."; }
        await direct;
        render();
        return;
      }
      const config = await new Promise((ok, reject) => {
        const script = el("script");
        script.onload = () => { ok(window.LeaFreshLocal); delete window.LeaFreshLocal; script.remove(); };
        script.onerror = () => reject(Error("The local helper is not configured."));
        script.src = "mapfresh/local.js";
        document.head.appendChild(script);
      });
      if (!config || !/^[a-f0-9]{64}$/.test(config.key) || !Number.isInteger(config.port)) throw Error("Missing local helper settings.");
      const request = async action => {
        const response = await fetch("http://127.0.0.1:" + config.port + "/" + action, {
          method:"POST", cache:"no-store", credentials:"omit", body:config.key,
          signal:AbortSignal.timeout(10000)
        });
        if (!response.ok) throw Error("Local helper could not check the installed version.");
        return response.json();
      };
      let data;
      for (let attempt = 0; attempt < 3; ++attempt) {
        try { data = await request("check"); break; }
        catch (e) { if (attempt === 2) throw e; await pause(1200); }
      }
      connected = true;
      const id = data.run;
      if (!/^[a-f0-9]{24}$/.test(id)) throw Error("Invalid local check identifier.");
      while (true) {
        if (data.failure) throw Error(data.failure);
        if (data.run !== id) throw Error("Local check changed during verification.");
        ingest(data);
        if (data.complete) break;
        await pause(2200);
        data = await request("state/" + id);
      }
    } catch (err) {
      if (!connected) return directCheck("Local helper unavailable.");
      feed = {attempted:new Date().toISOString()};
      failed = true;
      banner = "Check unavailable. " + err.message;
      render();
    }
  }
  render();
  check();
})();
