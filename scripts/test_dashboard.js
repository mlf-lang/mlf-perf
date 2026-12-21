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
const fetched = [];
let mockResponses = {
  './data/history.json': { ok: true, status: 200, json: async () => ({ entries: [legacy, newer] }) },
  './data/history-ncg.json': { ok: true, status: 200, json: async () => ({ entries: [] }) },
};
const makeButtons = (items, initial) => items.map(value => {
  const classes = new Set(value === initial ? ['active'] : []);
  const handlers = {};
  return {
    dataset: { series: value, range: value },
    classList: {
      add: cls => classes.add(cls),
      remove: cls => classes.delete(cls),
      toggle: (cls, force) => (force ? classes.add(cls) : classes.delete(cls)),
      contains: cls => classes.has(cls),
    },
    addEventListener: (event, fn) => { handlers[event] = fn; },
    click: () => handlers.click(),
  };
});
const seriesButtons = makeButtons(['llvm', 'mlf-ncg'], 'llvm');
const rangeButtons = makeButtons(['20', '50', 'all'], '20');
let fetchImpl = async url => mockResponses[url];
let failNextChart = false;
const context = {
  document: {
    querySelectorAll: sel => {
      if (sel === '.series-btn') return seriesButtons;
      if (sel === '.range-btn:not(.series-btn)') return rangeButtons;
      return [];
    },
    getElementById: id => elements.get(id),
  },
  fetch: async url => {
    fetched.push(url);
    return fetchImpl(url);
  },
  Chart: class {
    constructor(id, config) {
      if (failNextChart) {
        failNextChart = false;
        throw new Error('chart render failure');
      }
      charts[id] = config;
    }
    destroy() {}
  },
};
const ready = vm.runInNewContext(script, context);
const flush = () => new Promise(resolve => setImmediate(resolve));

ready.then(async () => {
  assert.equal(elements.get('empty-state').textContent, undefined);
  assert.equal(fetched[0], './data/history.json');
  assert.equal(elements.get('data-json-link').href, './data/history.json');
  assert.equal(elements.get('data-json-link').textContent, 'history.json ↗');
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
  assert.equal(charts['chart-size'].data.datasets[3].label, 'Hosted fused program.ll (MiB)');
  assert.equal(charts['chart-size'].data.datasets[4].label, 'Native split LLVM IR (MiB)');
  assert.match(elements.get('runs-tbody').innerHTML, /&lt;bad&gt;">超时/);

  // 1. Populated mlf-ncg series switches link, artifact chart, and wall tooltip cleanly.
  const ncgEntry = {
    commit_sha: '1'.repeat(40),
    commit_short: '1111111',
    commit_date: '2026-12-21T00:00:00Z',
    commit_message: 'Direct NCG baseline',
    timestamp_utc: '2026-12-21T00:05:00Z',
    trigger: 'workflow_dispatch',
    run_url: 'https://github.com/mlf-lang/mlf-perf/actions/runs/1',
    frozen_commit: '12661950e73943b1272188d3e59683650ea42fb6',
    backend: 'mlf-ncg',
    metrics: {
      wall_time: {
        emlf_s: 50, ghc_s: 100, ratio: 0.5, emlf_cpu_s: 49, ghc_cpu_s: 99,
        emlf_frontend_s: null, emlf_llvm_obj_s: null, emlf_ncg_obj_s: 49, emlf_link_s: 1,
      },
      peak_rss: { emlf_mib: 400, emlf_frontend_mib: 380, ghc_mib: 900 },
      artifact_size: {
        emlf_binary_mib: 10, ghc_binary_mib: 25,
        program_ll_mib: null, program_o_mib: 12.5, producer_emlf_mib: 40,
      },
      rts_allocated: { emlf_bytes: 1000, emlf_gib: 0.001, ghc_bytes: 2000, ghc_gib: 0.002, emlf_max_live_mib: 100 },
      native: {
        wall_s: 110, cpu_s: 108, ratio_over_ghc_wall: 1.1, setup_wall_s: 120,
        peak_rss_mib: 800, binary_mib: 14, llvm_mib: null,
        objects_mib: 18.25, objects_file_count: 10, cold_dir_mib: 200,
        gc: { observed_allocated_gib: 5.5, complete_collection_seconds: 1.2, world_stopped_seconds: 0.8 },
      },
      matrix: {
        ghc_sampled_process_tree_peak_rss_mib: 950,
        lanes: {
          hosted_fused: { wall_s: 50, cpu_s: 49, ratio_over_ghc_wall: 0.5, peak_rss_mib: 400, endpoint: 'crate-plan-v1' },
          hosted_split: { wall_s: 90, cpu_s: 89, ratio_over_ghc_wall: 0.9, peak_rss_mib: 500, endpoint: 'production-split-hosted-v1' },
          native_fused: { wall_s: 60, cpu_s: 59, ratio_over_ghc_wall: 0.6, peak_rss_mib: 700, endpoint: 'crate-plan-native-v1' },
          native_split: { wall_s: 110, cpu_s: 108, ratio_over_ghc_wall: 1.1, peak_rss_mib: 800, endpoint: 'production-split-native-v1' },
        },
        ratios: {
          hosted_split_over_fused: 1.8, native_split_over_fused: 1.833333,
          fused_native_over_hosted: 1.2, split_native_over_hosted: 1.222222,
        },
      },
    },
  };
  mockResponses['./data/history-ncg.json'] = {
    ok: true,
    status: 200,
    json: async () => ({
      schema: 'mlf-perf-history-ncg-v1',
      backend: 'mlf-ncg',
      updated_at: '2026-12-21T00:05:00Z',
      entries: [ncgEntry],
    }),
  };
  // 1a. Delayed fetch hides old charts and ignores range clicks until load settles.
  let resolveDelayed;
  fetchImpl = url => (url === './data/history-ncg.json'
    ? new Promise(resolve => { resolveDelayed = resolve; })
    : Promise.resolve(mockResponses[url]));
  const chartSizeBefore = charts['chart-size'];
  seriesButtons[1].click();
  assert.equal(elements.get('dashboard').style.display, 'none');
  assert.equal(elements.get('meta-updated').textContent, '正在加载基准数据…');
  rangeButtons[1].click();
  assert.equal(charts['chart-size'], chartSizeBefore);
  resolveDelayed(mockResponses['./data/history-ncg.json']);
  await flush();
  fetchImpl = async url => mockResponses[url];

  assert.equal(fetched[fetched.length - 1], './data/history-ncg.json');
  assert.equal(elements.get('data-json-link').href, './data/history-ncg.json');
  assert.equal(elements.get('data-json-link').textContent, 'history-ncg.json ↗');
  assert.ok(seriesButtons[1].classList.contains('active'));
  assert.ok(!seriesButtons[0].classList.contains('active'));
  assert.equal(elements.get('dashboard').style.display, 'block');
  assert.equal(elements.get('empty-state').style.display, 'none');
  assert.equal(charts['chart-size'].data.datasets[3].label, 'Hosted fused program.o (MiB)');
  assert.deepEqual([...charts['chart-size'].data.datasets[3].data], [12.5]);
  assert.equal(charts['chart-size'].data.datasets[4].label, 'Native split objects (MiB)');
  assert.deepEqual([...charts['chart-size'].data.datasets[4].data], [18.25]);
  const ncgWallTip = charts['chart-wall'].options.plugins.tooltip.callbacks.afterBody([{ dataIndex: 0 }]);
  assert.match(ncgWallTip[0], /直接编译 \/ 链接 \(s\) 49\.00 \/ 1\.00/);
  const ncgSizeTip = charts['chart-size'].options.plugins.tooltip.callbacks.afterBody([{ dataIndex: 0 }]);
  assert.ok(ncgSizeTip.some(line => line.includes('Native object files: 10')));

  // 1b. Out-of-order response: late NCG response must not overwrite faster LLVM view.
  let resolveLateNcg;
  fetchImpl = url => (url === './data/history-ncg.json'
    ? new Promise(resolve => { resolveLateNcg = resolve; })
    : Promise.resolve(mockResponses[url]));
  seriesButtons[1].click();
  seriesButtons[0].click();
  await flush();
  assert.equal(elements.get('data-json-link').href, './data/history.json');
  assert.equal(charts['chart-size'].data.datasets[3].label, 'Hosted fused program.ll (MiB)');
  resolveLateNcg(mockResponses['./data/history-ncg.json']);
  await flush();
  assert.equal(elements.get('data-json-link').href, './data/history.json');
  assert.equal(charts['chart-size'].data.datasets[3].label, 'Hosted fused program.ll (MiB)');
  fetchImpl = async url => mockResponses[url];

  // 1c. Invalid NCG schema/backend on HTTP 200 fails closed.
  mockResponses['./data/history-ncg.json'] = {
    ok: true,
    status: 200,
    json: async () => ({ schema: 'mlf-perf-history-v1', updated_at: null, entries: [ncgEntry] }),
  };
  seriesButtons[1].click();
  await flush();
  assert.equal(elements.get('dashboard').style.display, 'none');
  assert.equal(elements.get('meta-updated').textContent, '加载失败');
  assert.match(elements.get('empty-state').textContent, /invalid mlf-ncg history schema/);

  // 2. Empty and 404 mlf-ncg show clean empty state without affecting LLVM.
  mockResponses['./data/history-ncg.json'] = {
    ok: true,
    status: 200,
    json: async () => ({ schema: 'mlf-perf-history-ncg-v1', backend: 'mlf-ncg', updated_at: null, entries: [] }),
  };
  seriesButtons[1].click();
  await flush();
  assert.equal(elements.get('dashboard').style.display, 'none');
  assert.equal(elements.get('empty-state').style.display, 'block');
  assert.match(elements.get('empty-state').innerHTML, /mlf-ncg/);

  mockResponses['./data/history-ncg.json'] = { ok: false, status: 404, json: async () => ({}) };
  seriesButtons[1].click();
  await flush();
  assert.equal(elements.get('dashboard').style.display, 'none');
  assert.equal(elements.get('empty-state').style.display, 'block');
  assert.match(elements.get('empty-state').innerHTML, /mlf-main-push-ncg/);

  // 3. HTTP 500 error names docs/data/history-ncg.json and resets meta-updated.
  mockResponses['./data/history-ncg.json'] = { ok: false, status: 500, json: async () => ({}) };
  seriesButtons[1].click();
  await flush();
  assert.equal(elements.get('dashboard').style.display, 'none');
  assert.equal(elements.get('meta-updated').textContent, '加载失败');
  assert.match(elements.get('empty-state').textContent, /docs\/data\/history-ncg\.json.*500/);

  // 4. Switching back to LLVM restores historical view cleanly.
  seriesButtons[0].click();
  await flush();
  assert.equal(elements.get('data-json-link').href, './data/history.json');
  assert.equal(elements.get('dashboard').style.display, 'block');
  assert.equal(elements.get('empty-state').style.display, 'none');
  assert.equal(charts['chart-size'].data.datasets[3].label, 'Hosted fused program.ll (MiB)');

  // 5. Render exception after renderKPIs clears and hides stale KPI/table panels.
  assert.ok(elements.get('kpi-grid').innerHTML.length > 0);
  assert.ok(elements.get('runs-tbody').innerHTML.length > 0);
  mockResponses['./data/history-ncg.json'] = {
    ok: true,
    status: 200,
    json: async () => ({
      schema: 'mlf-perf-history-ncg-v1',
      backend: 'mlf-ncg',
      updated_at: '2026-12-21T00:05:00Z',
      entries: [ncgEntry],
    }),
  };
  failNextChart = true;
  seriesButtons[1].click();
  await flush();
  assert.equal(elements.get('dashboard').style.display, 'none');
  assert.equal(elements.get('kpi-grid').innerHTML, '');
  assert.equal(elements.get('runs-tbody').innerHTML, '');
  assert.equal(elements.get('range-summary').textContent, '');
  assert.equal(elements.get('table-count').textContent, '');
  assert.equal(elements.get('meta-updated').textContent, '加载失败');
  assert.equal(elements.get('empty-state').style.display, 'block');
  assert.match(elements.get('empty-state').textContent, /chart render failure/);
  rangeButtons[1].click();
  assert.equal(elements.get('kpi-grid').innerHTML, '');
  assert.equal(elements.get('runs-tbody').innerHTML, '');
  console.log('Dashboard preserves legacy series, gaps, loading guards, and isolated mlf-ncg toggle.');
}).catch(err => {
  console.error(err);
  process.exit(1);
});
