// Exercise the chart and table inputs offline. No CDN or browser required.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const docs = path.resolve(__dirname, '../docs');
const html = fs.readFileSync(path.join(docs, 'index.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const legacy = require(path.join(docs, 'data/history.json')).entries
  .find(row => row.metrics.native && !row.metrics.matrix);
const newer = structuredClone(legacy);
newer.metrics.wall_time.ghc_s *= 0.999999;
newer.metrics.matrix = {
  lanes: {
    hosted_fused: { wall_s: 70, ratio_over_ghc_wall: 0.7 },
    hosted_split: { wall_s: 120, ratio_over_ghc_wall: 1.2 },
    native_fused: { status: 'timeout', error: '<bad>' },
    native_split: { wall_s: 180, ratio_over_ghc_wall: 1.8 },
  },
  ratios: { split_native_over_hosted: 1.5 },
};

const elements = new Map([...html.matchAll(/id="([^"]+)"/g)].map(([, id]) =>
  [id, { style: {}, getContext: () => id }]));
const charts = {};
const ready = vm.runInNewContext(script, {
  document: { querySelectorAll: () => [], getElementById: id => elements.get(id) },
  fetch: async () => ({ ok: true, json: async () => ({ entries: [legacy, newer] }) }),
  Chart: class {
    constructor(id, config) { charts[id] = config; }
  },
});
ready.then(() => {
  assert.equal(elements.get('empty-state').textContent, undefined);
  assert.match(elements.get('kpi-grid').innerHTML, />0\.00%<\/span>/);
  const wall = charts['chart-wall'];
  assert.equal(wall.options.spanGaps, false);
  assert.equal(wall.data.datasets.length, 5);
  const [ghc, hf, hs, nf, ns] = wall.data.datasets;
  assert.equal(ghc.data[0], legacy.metrics.wall_time.ghc_s);
  assert.equal(hf.data[0], legacy.metrics.wall_time.emlf_s);
  assert.equal(ns.data[0], legacy.metrics.native.wall_s);
  assert.deepEqual([...hs.data], [null, 120]);
  assert.deepEqual([...nf.data], [null, null]);
  assert.equal(charts['chart-ratio'].data.datasets[1].data[1], 1.2);
  assert.equal(charts['chart-pairs'].data.datasets[3].data[1], 1.5);
  assert.match(elements.get('runs-tbody').innerHTML, /&lt;bad&gt;">超时/);
  console.log('Dashboard preserves legacy series and gaps in the matched matrix.');
});
