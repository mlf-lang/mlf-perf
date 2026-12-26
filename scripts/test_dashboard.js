// Exercise the chart and table inputs offline. No CDN or browser required.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const docs = path.resolve(__dirname, '../docs');
const html = fs.readFileSync(path.join(docs, 'index.html'), 'utf8');
const script = fs.readFileSync(path.join(docs, 'benchmarks-game.js'), 'utf8') + '\n' + html.match(/<script>([\s\S]*?)<\/script>/)[1];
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
  './data/history-ncg.json': { ok: true, status: 200, json: async () => ({ schema: 'mlf-perf-history-ncg-v1', backend: 'mlf-ncg', entries: [] }) },
};
const makeButtons = (items, initial) => items.map(value => {
  const classes = new Set(value === initial ? ['active'] : []);
  const handlers = {};
  return {
    dataset: { series: value, range: value, overlap: value, lang: value },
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
const seriesButtons = makeButtons(['continuous', 'combined', 'mlf-ncg', 'llvm', 'game'], 'continuous');
const [btnContinuous, btnCombined, btnNcg, btnLlvm, btnGame] = seriesButtons;
const rangeButtons = makeButtons(['20', '50', 'all'], '20');
const overlapButtons = makeButtons(['common', 'union'], 'common');
const langButtons = makeButtons(['zh', 'en'], 'zh');
const [btnLangZh, btnLangEn] = langButtons;
let fetchImpl = async url => mockResponses[url];
let failNextChart = false;
const context = {
  queueMicrotask,
  document: {
    documentElement: { lang: 'zh-CN' },
    querySelectorAll: sel => {
      if (sel === '.series-btn') return seriesButtons;
      if (sel === '.range-select-btn') return rangeButtons;
      if (sel === '.overlap-btn') return overlapButtons;
      if (sel === '.lang-btn') return langButtons;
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
  // Default landing view is continuous, matching button order (continuous first).
  assert.match(html, /class="range-btn series-btn active" data-series="continuous">连续趋势<\/button>/);
  assert.ok(btnContinuous.classList.contains('active'));
  assert.ok(fetched.includes('./data/history.json') && fetched.includes('./data/history-ncg.json'));
  assert.equal(elements.get('data-json-link').href, './data/history.json');
  assert.equal(elements.get('data-json-link-secondary').style.display, 'inline');

  // Switch to LLVM to verify legacy series, gaps, and artifact labels.
  btnLlvm.click();
  await flush();
  assert.equal(elements.get('empty-state').textContent, undefined);
  assert.equal(elements.get('data-json-link').href, './data/history.json');
  assert.equal(elements.get('data-json-link').textContent, 'history.json ↗');
  assert.equal(elements.get('data-json-link-secondary').style.display, 'none');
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
  btnNcg.click();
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
  assert.ok(btnNcg.classList.contains('active'));
  assert.ok(!btnLlvm.classList.contains('active'));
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
  btnNcg.click();
  btnLlvm.click();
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
  btnNcg.click();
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
  btnNcg.click();
  await flush();
  assert.equal(elements.get('dashboard').style.display, 'none');
  assert.equal(elements.get('empty-state').style.display, 'block');
  assert.match(elements.get('empty-state').innerHTML, /mlf-ncg/);

  mockResponses['./data/history-ncg.json'] = { ok: false, status: 404, json: async () => ({}) };
  btnNcg.click();
  await flush();
  assert.equal(elements.get('dashboard').style.display, 'none');
  assert.equal(elements.get('empty-state').style.display, 'block');
  assert.match(elements.get('empty-state').innerHTML, /mlf-main-push-ncg/);

  // 3. HTTP 500 error names docs/data/history-ncg.json and resets meta-updated.
  mockResponses['./data/history-ncg.json'] = { ok: false, status: 500, json: async () => ({}) };
  btnNcg.click();
  await flush();
  assert.equal(elements.get('dashboard').style.display, 'none');
  assert.equal(elements.get('meta-updated').textContent, '加载失败');
  assert.match(elements.get('empty-state').textContent, /docs\/data\/history-ncg\.json.*500/);

  // 4. Switching back to LLVM restores historical view cleanly.
  btnLlvm.click();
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
  btnNcg.click();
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

  // 6. Combined view aligns by commit_sha, normalizes by each run's GHC, and toggles common/union.
  const pairedLlvm = structuredClone(ncgEntry);
  pairedLlvm.backend = 'llvm';
  pairedLlvm.metrics.wall_time.ghc_s = 100;
  pairedLlvm.metrics.wall_time.emlf_s = 80;
  pairedLlvm.metrics.wall_time.ratio = 0.8;
  pairedLlvm.metrics.artifact_size.program_ll_mib = 55;
  pairedLlvm.metrics.artifact_size.program_o_mib = 14;
  pairedLlvm.metrics.native.llvm_mib = 70;
  pairedLlvm.metrics.native.objects_mib = null;
  pairedLlvm.metrics.matrix.lanes.hosted_fused = { wall_s: 80, cpu_s: 79, ratio_over_ghc_wall: 0.8, peak_rss_mib: 850, endpoint: 'crate-plan-v1' };
  pairedLlvm.metrics.matrix.lanes.hosted_split = { wall_s: 100, cpu_s: 99, ratio_over_ghc_wall: 1.0, peak_rss_mib: 680, endpoint: 'production-split-hosted-v1' };
  pairedLlvm.metrics.matrix.lanes.native_fused = { wall_s: 90, cpu_s: 89, ratio_over_ghc_wall: 0.9, peak_rss_mib: 1400, endpoint: 'crate-plan-native-v1' };
  pairedLlvm.metrics.matrix.lanes.native_split = { wall_s: 120, cpu_s: 118, ratio_over_ghc_wall: 1.2, peak_rss_mib: 980, endpoint: 'production-split-native-v1' };

  const llvmOnly = structuredClone(pairedLlvm);
  llvmOnly.commit_sha = '2'.repeat(40);
  llvmOnly.commit_short = '2222222';
  llvmOnly.commit_date = '2026-12-20T00:00:00Z';

  const pairedNcg = structuredClone(ncgEntry);
  pairedNcg.metrics.wall_time.ghc_s = 150;
  pairedNcg.metrics.wall_time.emlf_s = 60;
  pairedNcg.metrics.wall_time.ratio = 0.4;
  pairedNcg.metrics.matrix.lanes.hosted_fused = { wall_s: 60, cpu_s: 59, ratio_over_ghc_wall: 0.4, peak_rss_mib: 800, endpoint: 'crate-plan-v1' };
  pairedNcg.metrics.matrix.lanes.hosted_split = { wall_s: 75, cpu_s: 74, ratio_over_ghc_wall: 0.5, peak_rss_mib: 640, endpoint: 'production-split-hosted-v1' };
  pairedNcg.metrics.matrix.lanes.native_fused = { wall_s: 67.5, cpu_s: 66, ratio_over_ghc_wall: 0.45, peak_rss_mib: 1000, endpoint: 'crate-plan-native-v1' };
  pairedNcg.metrics.matrix.lanes.native_split = { wall_s: 90, cpu_s: 89, ratio_over_ghc_wall: 0.6, peak_rss_mib: 870, endpoint: 'production-split-native-v1' };

  const ncgOnly = structuredClone(pairedNcg);
  ncgOnly.commit_sha = '3'.repeat(40);
  ncgOnly.commit_short = '3333333';
  ncgOnly.commit_date = '2026-12-22T00:00:00Z';

  mockResponses['./data/history.json'] = {
    ok: true,
    status: 200,
    json: async () => ({ schema: 'mlf-perf-history-v1', updated_at: '2026-12-21T00:05:00Z', entries: [llvmOnly, pairedLlvm] }),
  };
  mockResponses['./data/history-ncg.json'] = {
    ok: true,
    status: 200,
    json: async () => ({ schema: 'mlf-perf-history-ncg-v1', backend: 'mlf-ncg', updated_at: '2026-12-22T00:05:00Z', entries: [pairedNcg, ncgOnly] }),
  };

  btnCombined.click();
  await flush();
  assert.equal(elements.get('dashboard').style.display, 'block');
  assert.equal(elements.get('combined-filter-group').style.display, 'inline-flex');
  assert.equal(elements.get('data-json-link-secondary').style.display, 'inline');
  assert.equal(elements.get('chart-title-wall').textContent, '1. MLF / GHC 归一化耗时比对比');
  assert.equal(elements.get('chart-title-ratio').textContent, '2. mlf-ncg / LLVM 归一化加速比');
  // Common-only default filters to just commit 1111111.
  assert.deepEqual([...charts['chart-wall'].data.labels], ['1111111']);
  assert.equal(charts['chart-wall'].data.datasets[0].label, 'Hosted fused (NCG)');
  assert.equal(charts['chart-wall'].data.datasets[0].data[0], 0.4);
  assert.equal(charts['chart-wall'].data.datasets[1].label, 'Hosted fused (LLVM)');
  assert.equal(charts['chart-wall'].data.datasets[1].data[0], 0.8);
  assert.equal(charts['chart-ratio'].data.datasets[0].data[0], 0.5);
  assert.match(elements.get('kpi-grid').innerHTML, /0\.500×/);
  assert.match(elements.get('kpi-grid').innerHTML, /-50\.00%/);
  assert.match(elements.get('kpi-grid').innerHTML, /1\.500×/);
  assert.match(elements.get('kpi-grid').innerHTML, /delta-warn">\+50\.00%/);
  assert.match(elements.get('range-summary').textContent, /共同提交 1 次 · 并集 3 次 · 仅共同提交展示 1 次/);

  // Union toggle keeps llvm-only, paired, and ncg-only commits with explicit null gaps.
  overlapButtons[1].click();
  assert.deepEqual([...charts['chart-wall'].data.labels], ['2222222', '1111111', '3333333']);
  assert.deepEqual([...charts['chart-wall'].data.datasets[0].data], [null, 0.4, 0.4]);
  assert.deepEqual([...charts['chart-wall'].data.datasets[1].data], [0.8, 0.8, null]);
  assert.deepEqual([...charts['chart-ratio'].data.datasets[0].data], [null, 0.5, null]);
  assert.match(elements.get('runs-tbody').innerHTML, /仅 NCG/);
  assert.match(elements.get('runs-tbody').innerHTML, /仅 LLVM/);

  // Out-of-order combined fetch must not overwrite subsequent LLVM switch.
  let resolveLateCombined;
  fetchImpl = url => (url === './data/history-ncg.json'
    ? new Promise(resolve => { resolveLateCombined = resolve; })
    : Promise.resolve(mockResponses[url]));
  btnCombined.click();
  btnLlvm.click();
  await flush();
  assert.equal(elements.get('combined-filter-group').style.display, 'none');
  assert.equal(elements.get('data-json-link-secondary').style.display, 'none');
  assert.equal(elements.get('chart-title-wall').textContent, '1. 冷构建耗时');
  resolveLateCombined(mockResponses['./data/history-ncg.json']);
  await flush();
  assert.equal(elements.get('combined-filter-group').style.display, 'none');
  assert.equal(elements.get('chart-title-wall').textContent, '1. 冷构建耗时');
  fetchImpl = async url => mockResponses[url];

  // Combined mode fails closed on invalid NCG schema and on 404.
  mockResponses['./data/history-ncg.json'] = {
    ok: true,
    status: 200,
    json: async () => ({ schema: 'mlf-perf-history-v1', entries: [pairedNcg] }),
  };
  btnCombined.click();
  await flush();
  assert.equal(elements.get('dashboard').style.display, 'none');
  assert.equal(elements.get('meta-updated').textContent, '加载失败');
  assert.match(elements.get('empty-state').textContent, /invalid mlf-ncg history schema/);

  mockResponses['./data/history-ncg.json'] = { ok: false, status: 404, json: async () => ({}) };
  btnCombined.click();
  await flush();
  assert.equal(elements.get('dashboard').style.display, 'none');
  assert.equal(elements.get('empty-state').style.display, 'block');
  assert.match(elements.get('empty-state').innerHTML, /mlf-ncg/);

  // Real repo history files load cleanly in combined mode.
  const realLlvm = require(path.join(docs, 'data/history.json'));
  const realNcg = require(path.join(docs, 'data/history-ncg.json'));
  const realLlvmShas = new Set(realLlvm.entries.map(e => e.commit_sha));
  const realCommonCount = realNcg.entries.filter(e => realLlvmShas.has(e.commit_sha)).length;
  mockResponses['./data/history.json'] = { ok: true, status: 200, json: async () => realLlvm };
  mockResponses['./data/history-ncg.json'] = { ok: true, status: 200, json: async () => realNcg };
  overlapButtons[0].click();
  rangeButtons[2].click();
  btnCombined.click();
  await flush();
  assert.equal(elements.get('dashboard').style.display, 'block');
  assert.equal(charts['chart-wall'].data.labels.length, realCommonCount);
  assert.ok(charts['chart-ratio'].data.datasets.length === 5);

  // 7. Continuous trend stitches historical LLVM and post-cutover mlf-ncg into one line per route.
  mockResponses['./data/history.json'] = {
    ok: true,
    status: 200,
    json: async () => ({ schema: 'mlf-perf-history-v1', updated_at: '2026-12-21T00:05:00Z', entries: [llvmOnly, pairedLlvm] }),
  };
  mockResponses['./data/history-ncg.json'] = {
    ok: true,
    status: 200,
    json: async () => ({ schema: 'mlf-perf-history-ncg-v1', backend: 'mlf-ncg', updated_at: '2026-12-22T00:05:00Z', entries: [pairedNcg, ncgOnly] }),
  };
  btnContinuous.click();
  await flush();
  assert.equal(elements.get('dashboard').style.display, 'block');
  assert.equal(elements.get('combined-filter-group').style.display, 'none');
  assert.equal(elements.get('data-json-link-secondary').style.display, 'inline');
  assert.equal(elements.get('chart-title-wall').textContent, '1. 冷构建耗时（连续趋势）');
  assert.deepEqual([...charts['chart-wall'].data.labels], ['2222222', '1111111', '3333333']);
  assert.equal(charts['chart-wall'].data.datasets.length, 5);
  assert.deepEqual([...charts['chart-wall'].data.datasets[1].data], [80, 60, 60]);
  assert.equal(charts['chart-wall'].options.plugins.cutoverLine.index, 1);
  assert.deepEqual([...charts['chart-wall'].data.datasets[1].segment.borderDash({ p1DataIndex: 0 })], [4, 4]);
  assert.deepEqual([...charts['chart-wall'].data.datasets[1].segment.borderDash({ p1DataIndex: 1 })], []);
  assert.equal(charts['chart-size'].data.datasets[3].label, 'Hosted fused program.o (MiB)');
  assert.deepEqual([...charts['chart-size'].data.datasets[3].data], [14, 12.5, 12.5]);
  assert.match(elements.get('runs-tbody').innerHTML, /badge-ncg">mlf-ncg/);
  assert.match(elements.get('runs-tbody').innerHTML, /badge-llvm">LLVM/);
  assert.match(elements.get('range-summary').textContent, /历史 LLVM 1 次 \+ mlf-ncg 2 次/);
  assert.match(elements.get('range-summary').textContent, /切换点 1111111/);

  // Real repo history files load cleanly in continuous mode.
  mockResponses['./data/history.json'] = { ok: true, status: 200, json: async () => realLlvm };
  mockResponses['./data/history-ncg.json'] = { ok: true, status: 200, json: async () => realNcg };
  btnContinuous.click();
  await flush();
  assert.equal(elements.get('dashboard').style.display, 'block');
  assert.equal(charts['chart-wall'].data.labels.length, realLlvm.entries.length);
  assert.equal(charts['chart-wall'].data.datasets.length, 5);
  const expectedCutover = realLlvm.entries.findIndex(e => e.commit_sha === realNcg.entries[0].commit_sha);
  assert.equal(charts['chart-wall'].options.plugins.cutoverLine.index, expectedCutover);

  // Switching back to LLVM restores single-backend header and hides secondary JSON link.
  btnLlvm.click();
  await flush();
  assert.equal(elements.get('data-json-link-secondary').style.display, 'none');
  assert.equal(elements.get('chart-title-wall').textContent, '1. 冷构建耗时');

  // KPI cards include inline sparkline SVGs and clickable detail attributes.
  assert.match(elements.get('kpi-grid').innerHTML, /<div class="kpi-spark"><svg/);
  assert.match(elements.get('kpi-grid').innerHTML, /data-open-kpi="hosted_fused"/);
  assert.match(html, /id="detail-modal"/);
  assert.match(html, /data-open-chart="chart-wall"/);
  assert.match(html, /data-open-chart="chart-bdwgc"/);

  // Opening chart and KPI detail modals populates title, stats, explanation, and expanded chart.
  vm.runInNewContext('openChartModal("chart-wall")', context);
  assert.equal(elements.get('modal-title').textContent, '1. 冷构建耗时');
  assert.match(elements.get('modal-stats').innerHTML, /窗口中位数/);
  assert.match(elements.get('modal-explain').innerHTML, /测的是什么/);
  assert.ok(charts['modal-canvas']);

  vm.runInNewContext('openKpiModal("hosted_fused")', context);
  assert.match(elements.get('modal-title').textContent, /Hosted fused/);
  assert.equal(charts['modal-canvas'].data.datasets.length, 2);

  vm.runInNewContext('stepModal(1)', context);
  assert.match(elements.get('modal-title').textContent, /Hosted split/);

  vm.runInNewContext('closeModal()', context);
  assert.equal(vm.runInNewContext('STATE.modal.kind', context), null);

  // Cross-seed panel stays hidden when absent, and renders when metrics.cross_seed_llvm is present.
  assert.equal(elements.get('cross-seed-panel').style.display, 'none');
  const crossEntry = structuredClone(ncgEntry);
  crossEntry.metrics.cross_seed_llvm = {
    seed_backend: 'llvm',
    output_backend: 'mlf-ncg',
    lanes: {
      native_fused: { wall_s: 75, peak_rss_mib: 1000 },
      native_split: { wall_s: 100, peak_rss_mib: 900 },
    },
    ratios: {
      fused_ncg_seed_over_llvm_seed: 0.8,
      split_ncg_seed_over_llvm_seed: 1.1,
    },
  };
  mockResponses['./data/history-ncg.json'] = {
    ok: true,
    status: 200,
    json: async () => ({ schema: 'mlf-perf-history-ncg-v1', backend: 'mlf-ncg', updated_at: '2026-12-22T00:00:00Z', entries: [crossEntry] }),
  };
  btnNcg.click();
  await flush();
  assert.equal(elements.get('cross-seed-panel').style.display, 'block');
  assert.equal(elements.get('cross-seed-wall-panel').style.display, 'block');
  assert.equal(charts['chart-cross-seed'].data.datasets[0].data[0], 0.8);
  assert.equal(charts['chart-cross-seed'].data.datasets[1].data[0], 1.1);
  assert.equal(charts['chart-cross-seed-wall'].data.datasets.length, 7);
  assert.equal(charts['chart-cross-seed-wall'].data.datasets[0].data[0], 60);
  assert.equal(charts['chart-cross-seed-wall'].data.datasets[1].data[0], 75);
  assert.equal(charts['chart-cross-seed-wall'].data.datasets[2].data[0], 50);
  assert.match(elements.get('cross-seed-summary').textContent, /Fused 0\.800× \/ Split 1\.100×/);
  assert.match(elements.get('cross-seed-wall-summary').textContent, /Fused GHC\/LLVM\/NCG: 50\.0 \/ 75\.0 \/ 60\.0s/);
  assert.equal(elements.get('pinned-codegen-ratio-panel').style.display, 'none');
  assert.equal(elements.get('pinned-codegen-wall-panel').style.display, 'none');

  // 7b. Pinned-MLF longitudinal codegen quality charts (Charts 11 & 12) render when metrics.pinned_codegen exists.
  const pinnedEntry = structuredClone(crossEntry);
  pinnedEntry.metrics.pinned_codegen = {
    schema: 'pinned-codegen-v1',
    pin_commit: 'b58dab38143101ee877f81bdeeb403514900e07a',
    pin_commit_short: 'b58dab3',
    output_backend: 'mlf-ncg',
    setup_wall_s: { ghc_seed: 0.0, llvm_seed: 70.0, ncg_seed: 45.0 },
    lanes: {
      ghc_seed: { wall_s: 44.0, cpu_s: 44.0, peak_rss_mib: 800 },
      llvm_seed: { wall_s: 56.0, cpu_s: 56.0, peak_rss_mib: 900 },
      ncg_seed: { wall_s: 50.0, cpu_s: 50.0, peak_rss_mib: 850 },
    },
    ratios: {
      ncg_over_llvm_wall: 0.892857,
      ncg_over_ghc_wall: 1.136364,
      llvm_over_ghc_wall: 1.272727,
    },
  };
  mockResponses['./data/history-ncg.json'] = {
    ok: true,
    status: 200,
    json: async () => ({ schema: 'mlf-perf-history-ncg-v1', backend: 'mlf-ncg', updated_at: '2026-12-22T00:00:00Z', entries: [pinnedEntry] }),
  };
  btnNcg.click();
  await flush();
  assert.equal(elements.get('pinned-codegen-ratio-panel').style.display, 'block');
  assert.equal(elements.get('pinned-codegen-wall-panel').style.display, 'block');
  assert.equal(charts['chart-pinned-codegen-ratio'].data.datasets.length, 4);
  assert.equal(charts['chart-pinned-codegen-ratio'].data.datasets[0].data[0], 0.892857);
  assert.equal(charts['chart-pinned-codegen-wall'].data.datasets.length, 3);
  assert.equal(charts['chart-pinned-codegen-wall'].data.datasets[0].data[0], 50.0);
  assert.equal(charts['chart-pinned-codegen-wall'].data.datasets[2].data[0], 44.0);
  assert.match(elements.get('pinned-codegen-ratio-summary').textContent, /mlf@b58dab3: NCG\/LLVM 0\.893×/);
  assert.match(elements.get('pinned-codegen-wall-summary').textContent, /GHC\/LLVM\/NCG: 44\.0 \/ 56\.0 \/ 50\.0s/);

  // 8. Language switch (zh <-> en) updates static controls, chart headers, summaries, tables, and modal.
  btnLangEn.click();
  await flush();
  assert.equal(context.document.documentElement.lang, 'en');
  assert.equal(btnContinuous.textContent, 'Continuous');
  assert.equal(btnCombined.textContent, 'Combined');
  assert.equal(elements.get('chart-title-wall').textContent, '1. Cold build wall time');
  assert.equal(elements.get('chart-title-cross-seed').textContent, '9. Same-round seed ratio (NCG / LLVM)');
  assert.equal(elements.get('chart-title-cross-seed-wall').textContent, '10. Same-round multi-seed wall time');
  assert.equal(elements.get('chart-title-pinned-codegen-ratio').textContent, '11. Pinned-MLF codegen ratio (mlf@PIN)');
  assert.equal(elements.get('chart-title-pinned-codegen-wall').textContent, '12. Pinned-MLF absolute wall time (mlf@PIN)');
  assert.equal(charts['chart-cross-seed'].data.datasets[2].label, '1.0× baseline (parity)');
  assert.equal(charts['chart-cross-seed-wall'].data.datasets[6].label, 'GHC -O2 ref');
  assert.equal(charts['chart-pinned-codegen-wall'].data.datasets[2].label, 'GHC -O2 constant ref');
  assert.match(elements.get('cross-seed-summary').textContent, /^Latest /);
  assert.match(elements.get('table-count').textContent, /^Showing /);
  assert.match(elements.get('runs-thead').innerHTML, /<th>Message<\/th>/);
  assert.match(elements.get('kpi-grid').innerHTML, /Same-run baseline/);
  assert.match(elements.get('meta-updated').textContent, /^Updated:/);
  btnLangZh.click();
  await flush();
  assert.equal(context.document.documentElement.lang, 'zh-CN');
  assert.equal(btnContinuous.textContent, '连续趋势');
  assert.equal(elements.get('chart-title-cross-seed-wall').textContent, '10. 同轮不同 seed 绝对耗时');

  // The Game suite owns its data, run selection, chart navigation, and evidence links.
  const gameUrl = './data/benchmarks-game.json';
  const game = require(path.join(docs, 'data/benchmarks-game.json'));
  const reference = game.entries.find(e => e.run_id === 51924958583);
  const previous = game.entries.find(e => e.run_id === 51869314489);
  const fixture = { ...game, entries: [game.entries[0], previous, reference] };
  mockResponses[gameUrl] = { ok: true, status: 200, json: async () => fixture };
  btnGame.click();
  await flush();
  assert.equal(elements.get('game-panel').style.display, 'block');
  assert.equal(elements.get('dashboard').style.display, 'none');
  assert.equal(elements.get('frozen-controls').style.display, 'none');
  assert.equal(elements.get('data-json-link').href, gameUrl);
  assert.equal(elements.get('data-json-link-secondary').style.display, 'none');
  assert.match(elements.get('suite-spec').textContent, /macOS arm64/);
  assert.match(elements.get('game-kpi-runtime').innerHTML, /1\.239×/);
  assert.match(elements.get('game-kpi-compilation').innerHTML, /1\.784×/);
  assert.match(elements.get('game-kpi-gates').innerHTML, /20\/20/);
  assert.match(elements.get('game-source').innerHTML, /51924958583/);
  assert.match(elements.get('game-tbody').innerHTML, /84\.59 \/ 5\.28/);
  assert.equal(charts['chart-game-runtime'].data.datasets[0].data.length, 10);
  assert.equal(charts['chart-game-runtime'].data.datasets[0].data[0], 0.638941102223);
  assert.equal(charts['chart-game-runtime'].options.scales.x.suggestedMax, 2);
  assert.equal(charts['chart-game-compilation'].options.scales.x.suggestedMax, 3);
  const segment = charts['chart-game-trend'].data.datasets[0].segment;
  assert.equal(segment.borderColor({ p0DataIndex: 0, p1DataIndex: 1 }), 'transparent');
  assert.equal(segment.borderColor({ p0DataIndex: 1, p1DataIndex: 2 }), undefined);
  const workload = elements.get('game-workload');
  workload.value = 'regex-redux';
  workload.onchange();
  assert.equal(charts['chart-game-trend'].data.datasets[1].data[2], 2.937559987203);
  charts['chart-game-trend'].options.onClick({}, [{ index: 1 }]);
  await flush();
  assert.match(elements.get('game-kpi-gates').innerHTML, /18\/20/);
  assert.equal((elements.get('game-tbody').innerHTML.match(/game-fail/g) || []).length, 2);
  btnLangEn.click();
  assert.equal(workload.value, 'regex-redux');
  assert.match(elements.get('chart-title-game-trend').textContent, /History · regex-redux/);
  assert.match(elements.get('chart-unit-game-runtime').textContent, /9\/10 passed/);
  context.openChartModal('chart-game-compilation');
  assert.match(elements.get('modal-title').textContent, /Compilation ratio/);
  context.stepModal(1);
  assert.match(elements.get('modal-title').textContent, /History/);
  context.closeModal();
  btnContinuous.click();
  await flush();
  assert.equal(elements.get('game-panel').style.display, 'none');
  assert.equal(elements.get('game-run').style.display, 'none');
  assert.equal(elements.get('dashboard').style.display, 'block');
  assert.match(elements.get('suite-spec').textContent, /Frozen 108/);
  mockResponses[gameUrl].json = async () => ({ ...game, limits: { runtime: 5, compilation: 3 } });
  btnGame.click();
  await flush();
  assert.equal(elements.get('game-panel').style.display, 'none');
  assert.match(elements.get('empty-state').textContent, /invalid Benchmarks Game protocol/);

  console.log('Dashboard preserves legacy series, gaps, loading guards, isolated mlf-ncg toggle, combined view, continuous trend view, Benchmarks Game, and zh/en i18n.');
}).catch(err => {
  console.error(err);
  process.exit(1);
});
