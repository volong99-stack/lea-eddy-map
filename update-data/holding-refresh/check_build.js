// Runs the map's own no-capable-well.js on a holding data file, exactly as the page does, and saves every case result.
// node check_build.js <map root> <holding file> <out.json> [YYYY-MM-DD]
const fs = require('fs'), vm = require('vm'), [root, holding, out, day] = process.argv.slice(2);
const el = () => ({ style: {}, setAttribute() { }, addEventListener() { }, appendChild() { } }), ctx = { console, setTimeout, clearTimeout };
ctx.window = ctx;
ctx.document = { readyState: 'loading', addEventListener() { }, querySelector: () => null, createElement: el, body: el(), head: el() };
vm.createContext(ctx);
for (const f of ['operator-links.js', 'data/wells-points.js', 'data/idle-wells.js', 'data/bottom-holes.js', 'data/leases.js', 'data/agreements.js', 'data/participating.js', 'data/onrr-holding.js', holding, 'no-capable-well.js'])
  vm.runInContext(fs.readFileSync(f === holding ? holding : root + '/' + f, 'utf8'), ctx, { filename: f });
const N = ctx.NMNoCapableWell, W = ctx.NM_WELLS_POINTS, today = day ? new Date(day + 'T12:00:00') : new Date();
const p0 = N.prepare(W, ctx.NM_IDLE_WELLS), standing = N.computeStanding(W, p0), P = N.prepare(W, ctx.NM_IDLE_WELLS, ctx.NM_BOTTOM_HOLES);
P.holding = N.buildHolding(P, ctx.NM_ONRR_HOLDING, ctx.NM_AGREEMENTS.features, ctx.NM_PARTICIPATING.features, { accuracy: ctx.NM_HOLDING_ACCURACY, today });
const R = { cases: {}, buttons: {} };
for (const e of P.holding.cases.values()) if (e.kind !== 'OTHER') R.cases[e.serial] = { k: e.kind, r: e.result, w: [...e.heldWells].sort(), n: e.note, name: e.name || '' };
for (const f of ctx.NM_LEASES.features) if (N.isAuthorized(f)) { const e = P.holding.lease(f); R.cases[e.serial] = { k: 'LEASE', r: e.result, w: [...e.heldWells].sort(), n: e.note, name: '' }; }
const A = {
  leases: N.analyzeFeatures(ctx.NM_LEASES.features, P, standing, { today, leases: true }),
  cas: N.analyzeFeatures(ctx.NM_AGREEMENTS.features, P, standing, { today, predicate: N.isCA }),
  pas: N.analyzeFeatures(ctx.NM_PARTICIPATING.features, P, standing, { today })
};
for (const k in A) R.buttons[k] = { listed: A[k].listed, confirmed: A[k].confirmed, estimated: A[k].estimated, unknown: A[k].termUnknown, aside: A[k].setAside, putBack: A[k].putBack };
fs.writeFileSync(out, JSON.stringify(R));
console.log(JSON.stringify(R.buttons), 'cases', Object.keys(R.cases).length);
