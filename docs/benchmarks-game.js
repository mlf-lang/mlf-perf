// Independent of the frozen-build routes. Reuse the dashboard palette, charts and detail modal.
const BenchmarksGame = (() => {
  const el = id => document.getElementById(id);
  const repo = 'https://github.com/mlf-lang/mlf';
  const dims = ['runtime', 'compilation'];
  const label = dim => dim === 'runtime' ? tr('运行', 'Runtime') : tr('编译', 'Compilation');
  const color = dim => dim === 'runtime' ? palette().native : palette().ll;
  const ratio = value => fmtNum(value, 3, '×');
  const ms = metric => fmtNum(metric.wall_s * 1000, 2);
  const mib = metric => fmtNum(metric.peak_rss_bytes / 1048576, 2);
  const gate = dim => dim === 'runtime' ? 2 : 3;
  const backend = entry => entry.candidate_backend === 'unspecified'
    ? tr('未记录', 'unrecorded') : entry.candidate_backend;
  const mode = entry => entry.runtime_mode === 'precompiled-archive'
    ? tr('预编译运行库', 'Precompiled runtime') : tr('从源码编译运行库', 'Runtime from source');
  const names = () => [tr('全部项目几何平均', 'Geometric mean'), ...STATE.allEntries.at(-1).workloads.map(w => w.name)];
  const selected = () => STATE.allEntries[Number(el('game-run').value)];

  function init(entries) {
    const run = el('game-run');
    run.innerHTML = entries.map((entry, i) =>
      `<option value="${i}">${fmtDateShort(entry.created_at)} UTC · ${escapeHtml(entry.commit.slice(0, 7))} · ${entry.passed}/20</option>`
    ).reverse().join('');
    run.value = String(entries.length - 1);
    run.style.display = 'block';
    run.onchange = applyRange;
    el('game-workload').onchange = () => trend(STATE.allEntries);
  }

  function stats() {
    const entry = selected();
    const values = dims.map(dim => {
      const faster = entry.workloads.filter(row => row[dim].ratio < 1).length;
      return {
        label: tr(`${label(dim)}耗时比 · 几何平均`, `${label(dim)} ratio · geometric mean`),
        value: ratio(entry.geomean[dim]), color: color(dim),
        note: tr(`${faster} / 10 项快于 C`, `Faster than C on ${faster} / 10`),
      };
    });
    values.push({
      label: tr('通过门禁', 'Checks passed'), value: `${entry.passed}/20`,
      color: entry.passed === 20 ? palette().hostedSplit : palette().gcComplete,
      note: tr(`${entry.passed * 5}% · 运行和编译各 10 项`, `${entry.passed * 5}% · 10 runtime and 10 compilation checks`),
    });
    return values;
  }

  function explain() {
    return {
      what: tr(
        '在 macOS arm64 上，MLF 程序经 LLVM -O2 生成，C 程序用 Clang -O3 编译。每项用相同输入测量 7 次，取两种语言各自的耗时中位数相除。',
        'On macOS arm64, MLF uses LLVM -O2 and C uses Clang -O3. Each ratio divides the two median wall times from seven samples on the same input.'),
      how: [
        tr('MLF / C 低于 1× 表示 MLF 更快。橙色虚线标出门禁，红色条表示未通过。', 'Below 1× means MLF is faster. Amber dashes mark the limit. Red bars failed a check.'),
        tr('运行上限 2×，编译上限 3×。20 个判定取自原始报告，几何平均只用于汇总。', 'Limits are 2× for runtime and 3× for compilation. The report supplies all 20 verdicts. Geometric means only summarize the results.'),
      ],
      note: tr('趋势按报告时间排列。编译器构建后端或运行库模式变化时断开连线。峰值内存取每次测量中最高的进程 RSS，再取 7 次中位数。',
        'Runs are ordered by upload time. Lines break when the compiler build backend or runtime mode changes. Peak RSS is the median of seven per-sample process maxima.'),
    };
  }

  function bars(entry, dim) {
    const c = palette();
    const items = entry.workloads.map(row => row[dim]);
    const limit = gate(dim);
    const pass = items.filter(m => m.passed).length;
    el('chart-title-game-' + dim).textContent = tr(`${label(dim)}耗时比`, `${label(dim)} ratio`) + ' · MLF / C';
    el('chart-unit-game-' + dim).textContent = tr(
      `1× 持平 · 门禁 ≤ ${limit}× · ${pass}/10 通过`, `1× parity · limit ≤ ${limit}× · ${pass}/10 passed`);
    const options = commonChartOptions(entry.workloads);
    options.indexAxis = 'y';
    options.interaction.axis = 'y';
    options.layout = { padding: { right: 64 } };
    options.plugins.legend = { display: false };
    options.plugins.tooltip.callbacks = {
      label({ dataIndex: i }) {
        const m = items[i];
        return [`MLF / C  ${ratio(m.ratio)}  ${m.passed ? '✓' : '✕'}`,
          `MLF  ${ms(m.mlf)} ms · ${mib(m.mlf)} MiB`, `C    ${ms(m.c)} ms · ${mib(m.c)} MiB`];
      },
    };
    options.scales = {
      x: { min: 0, suggestedMax: limit, grid: { color: c.grid }, border: { display: false },
        ticks: { color: c.legendText, maxTicksLimit: 7, callback: v => v + '×' } },
      y: { grid: { display: false }, border: { display: false },
        ticks: { autoSkip: false, color: c.legendText, font: { size: 11 } } },
    };
    mountChart('chart-game-' + dim, {
      type: 'bar', options,
      data: { labels: entry.workloads.map(row => row.name), datasets: [{
        label: 'MLF / C', data: items.map(m => m.ratio), borderRadius: 3, maxBarThickness: 14,
        backgroundColor: items.map(m => m.passed ? color(dim) : c.gcStopped),
      }] },
      plugins: [{
        id: 'gameThresholds',
        afterDatasetsDraw({ ctx, chartArea: area, scales: { x, y } }) {
          ctx.save();
          for (const mark of [1, limit]) {
            const at = x.getPixelForValue(mark);
            ctx.strokeStyle = mark === 1 ? c.legendText : c.gcComplete;
            ctx.setLineDash(mark === 1 ? [] : [4, 3]);
            ctx.beginPath();
            ctx.moveTo(at, area.top);
            ctx.lineTo(at, area.bottom);
            ctx.stroke();
          }
          ctx.font = '11px ui-monospace, Menlo, monospace';
          ctx.textAlign = 'right';
          ctx.textBaseline = 'middle';
          items.forEach((m, i) => {
            ctx.fillStyle = m.passed ? c.tooltipTitle : c.gcStopped;
            ctx.fillText(ratio(m.ratio), area.right + 62, y.getPixelForValue(i));
          });
          ctx.restore();
        },
      }],
    });
  }

  function trend(entries) {
    const selector = el('game-workload');
    const workload = selector.value;
    const metric = (entry, dim) => workload
      ? entry.workloads.find(row => row.name === workload)[dim].ratio
      : entry.geomean[dim];
    const c = palette();
    const current = selected();
    el('chart-title-game-trend').textContent = tr('历史趋势', 'History') + ' · ' + (workload || names()[0]);
    el('chart-unit-game-trend').textContent = tr(
      `${entries.length} 轮 · 对数刻度 · 点击数据点切换轮次`,
      `${entries.length} runs · log scale · click a point to select a run`);
    const options = commonChartOptions(entries);
    options.scales.y = {
      type: 'logarithmic', suggestedMin: 1, suggestedMax: 3, border: { display: false },
      grid: { color: ctx => ctx.tick.value === 1 ? c.baseline : c.grid },
      ticks: { color: c.legendText, callback: v => [0.1, 0.2, 0.3, 0.5, 1, 2, 3, 5, 10, 20, 30, 50, 100].includes(v) ? v + '×' : null },
    };
    options.scales.x.ticks.color = c.legendText;
    options.plugins.tooltip.callbacks = {
      title: items => {
        const entry = entries[items[0].dataIndex];
        return `${entry.commit.slice(0, 7)} · ${fmtDateShort(entry.created_at)} UTC`;
      },
      label: item => `${item.dataset.label}  ${ratio(item.raw)}`,
      afterBody: items => {
        const entry = entries[items[0].dataIndex];
        return [`${backend(entry)} · ${mode(entry)}`, tr(`全套通过 ${entry.passed}/20`, `Suite checks passed: ${entry.passed}/20`)];
      },
    };
    options.onClick = (_event, points) => {
      if (!points.length) return;
      // Chart.js still uses this chart to finish processing the click.
      // Defer the redraw (which destroys it) until that handler has returned.
      const index = points[0].index;
      queueMicrotask(() => {
        if (STATE.allEntries !== entries) return;
        el('game-run').value = String(index);
        if (STATE.modal.kind) closeModal();
        applyRange();
      });
    };
    const sameProtocol = (a, b) => a.runtime_mode === b.runtime_mode && a.candidate_backend === b.candidate_backend;
    mountChart('chart-game-trend', {
      type: 'line', options,
      data: {
        labels: entries.map(e => e.commit.slice(0, 7)),
        datasets: dims.map(dim => ({
          label: label(dim) + ' · MLF / C', data: entries.map(e => metric(e, dim)),
          borderColor: color(dim), backgroundColor: color(dim), borderWidth: 2,
          pointRadius: entries.map(e => e === current ? 5 : 2.5),
          pointHoverRadius: 5, pointBorderColor: c.tooltipBg,
          segment: { borderColor: ctx => sameProtocol(entries[ctx.p0DataIndex], entries[ctx.p1DataIndex])
            ? undefined : 'transparent' },
        })),
      },
    });
  }

  function table(entry) {
    el('game-table-title').textContent = tr('绝对耗时与峰值内存', 'Wall time and peak RSS') + ' · ' + entry.commit.slice(0, 7);
    el('game-table-note').textContent = tr(
      '每格先列 MLF，再列 C。每项测 7 次取中位数。多进程编译取各阶段中最高的进程 RSS。',
      'Each cell shows MLF then C. Medians of seven samples. Compilation uses the largest process peak per sample.');
    const link = el('game-method');
    link.href = `${repo}/blob/${entry.commit}/tools/release/run-benchmarks.sh`;
    link.textContent = tr('测量脚本 ↗', 'Measurement script ↗');
    const headers = [tr('项目', 'Workload'), tr('输入', 'Input')];
    for (const dim of dims) {
      headers.push(label(dim) + ' MLF / C', label(dim) + ' (ms)', label(dim) + ' RSS (MiB)');
    }
    el('game-thead').innerHTML = '<tr>' + headers.map(h => `<th scope="col">${h}</th>`).join('') + '</tr>';
    el('game-tbody').innerHTML = entry.workloads.map(row => {
      const cells = dims.map(dim => {
        const m = row[dim];
        return `<td class="${m.passed ? '' : 'game-fail'}">${m.passed ? '✓' : '✕'} ${ratio(m.ratio)}</td>
          <td>${ms(m.mlf)} / ${ms(m.c)}</td><td>${mib(m.mlf)} / ${mib(m.c)}</td>`;
      });
      return `<tr><th scope="row">${escapeHtml(row.name)}</th><td>${escapeHtml(row.input)}</td>${cells.join('')}</tr>`;
    }).join('');
  }

  function render(entries) {
    if (!entries.length) return;
    const entry = selected();
    const run = el('game-run');
    run.setAttribute?.('aria-label', tr('选择测量轮次', 'Select benchmark run'));
    const selector = el('game-workload');
    selector.setAttribute?.('aria-label', tr('选择历史趋势项目', 'Choose workload history'));
    const previous = selector.value || '';
    selector.innerHTML = names().map((name, i) =>
      `<option value="${i ? escapeHtml(name) : ''}">${escapeHtml(name)}</option>`).join('');
    selector.value = previous;
    el('game-caption').textContent = tr(
      `编译器构建后端 ${backend(entry)} · ${mode(entry)} · 7 次取中位数 · 低于 1× 表示 MLF 更快`,
      `Compiler build backend · ${backend(entry)} · ${mode(entry)} · Median of 7 · Below 1× means MLF is faster`);
    const sha = escapeHtml(entry.commit);
    const runId = Number(entry.run_id);
    el('game-source').innerHTML = `
      <a class="sha-link" href="${repo}/commit/${sha}" target="_blank" rel="noopener">${sha.slice(0, 7)} ↗</a>
      <a class="mono-link" href="${repo}/actions/runs/${runId}" target="_blank" rel="noopener">Run #${runId} ↗</a>`;
    stats().forEach(({ label, value, note, color }, i) => {
      const id = dims[i] || 'gates';
      el('game-kpi-' + id).innerHTML = `
        <span class="kpi-label"><span class="dot" style="background:${color}"></span>${label}</span>
        <span class="kpi-main"><span class="kpi-value">${value}</span>
          <span class="kpi-expand">↗</span></span>
        <span class="kpi-sub">${note}</span>`;
    });
    for (const dim of dims) bars(entry, dim);
    trend(entries);
    table(entry);
  }

  return { init, render, stats, explain };
})();
