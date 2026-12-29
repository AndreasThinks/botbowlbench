(() => {
  const section = document.querySelector('.analytics-rankings');
  const select = document.getElementById('analytics-view');
  if (!section || !select) return;
  const pool = section.dataset.pool || 'main';
  const status = document.getElementById('analytics-rank-status');
  const body = document.getElementById('analytics-rankings');
  const baseBody = document.getElementById('baseline-rankings');
  const wrap = document.getElementById('analytics-rank-wrap');
  const baseSection = document.getElementById('baseline-section');
  const meta = document.getElementById('analytics-rank-meta');
  const budget = document.getElementById('budget');
  const budgetValue = document.getElementById('budget-value');
  const svg = document.getElementById('frontier-chart');
  const chartContent = svg.querySelector('.chart-content');
  const ns = 'http://www.w3.org/2000/svg';
  let allModels = [], snapshot = '', sortBy = 'elo', sortDirection = -1, maxCost = 0, generation = 0;
  const fmt = (v, digits = 0) => v == null || !Number.isFinite(Number(v)) ? '—' : Number(v).toFixed(digits);
  const percent = v => v == null ? '—' : `${(Number(v) * 100).toFixed(1)}%`;
  const params = () => { const p = new URLSearchParams({ pool, view: select.value }); if (snapshot) p.set('snapshot', snapshot); const ceiling = Number(budget.value); if (maxCost && ceiling < maxCost) p.set('budget', budget.value); return p; };
  const metricValue = v => v == null || !Number.isFinite(Number(v)) ? '—' : String(v);
  const isFree = model => Number(model.cost) === 0;
  const uncertain = model => model.rank_lo == null || model.rank_hi == null ? 'Provisional · disconnected or insufficient evidence' : `Estimated rank range ${model.rank_lo}–${model.rank_hi}`;
  const sortModels = models => [...models].sort((a, b) => {
    const x = sortBy === 'rank' ? a.rank_lo : a[sortBy], y = sortBy === 'rank' ? b.rank_lo : b[sortBy];
    if (typeof x === 'string' || typeof y === 'string') return String(x ?? '').localeCompare(String(y ?? '')) * sortDirection;
    if (x == null && y == null) return 0; if (x == null) return 1; if (y == null) return -1;
    return (Number(x) - Number(y)) * sortDirection;
  });
  const filteredModels = () => { const ceiling = Number(budget.value), unrestricted = ceiling >= maxCost; return allModels.filter(m => isFree(m) || (m.cost == null ? unrestricted : Number(m.cost) <= ceiling)); };
  const clear = node => node.replaceChildren();
  const td = (value, title) => { const cell = document.createElement('td'); cell.textContent = value; if (title) cell.title = title; return cell; };
  function modelCell(model) {
    const cell = document.createElement(pool === 'main' ? 'th' : 'td');
    if (pool === 'main') cell.scope = 'row';
    if (pool === 'main') { const link = document.createElement('a'); link.href = `/models/${encodeURIComponent(model.id)}?${params()}`; link.textContent = model.name || model.id; cell.append(link); }
    else cell.textContent = model.name || model.id;
    return cell;
  }
  function addRankRow(model) {
    const row = document.createElement('tr'), rank = td(model.rank_lo == null ? 'Provisional' : `${model.rank_lo}–${model.rank_hi}`, uncertain(model));
    rank.setAttribute('aria-label', uncertain(model));
    row.append(rank, modelCell(model),
      td(`${fmt(model.elo)} · ${fmt(model.lo)}–${fmt(model.hi)}`, 'Elo estimate and 95% interval'),
      td(metricValue(model.played), `${model.played ?? 0} games in this filtered population`),
      td(`${model.wins ?? 0}–${model.draws ?? 0}–${model.losses ?? 0}`, 'Wins–draws–losses'),
      td(percent(model.top1), 'Estimated probability of finishing first'),
      td(percent(model.top3), 'Estimated probability of finishing in the top three'),
      td(percent(model.top5), 'Estimated probability of finishing in the top five'),
      td(model.cost == null ? 'Cost unavailable' : isFree(model) ? '$0.00 · free baseline' : `$${Number(model.cost).toFixed(3)}`, `${model.cost_games ?? 0} cost-qualified games`),
      td(model.frontier === true ? 'Yes' : '—'));
    body.append(row);
  }
  function renderTable() {
    clear(body); clear(baseBody);
    const ceiling = Number(budget.value), visible = filteredModels();
    const paidOrUnknown = visible.filter(m => !isFree(m));
    for (const model of sortModels(paidOrUnknown)) addRankRow(model);
    const free = sortModels(visible.filter(isFree));
    for (const model of free) {
      const row = document.createElement('tr'); row.append(modelCell(model), td(`${fmt(model.elo)} · ${fmt(model.lo)}–${fmt(model.hi)}`), td(metricValue(model.played)), td(`${model.wins ?? 0}–${model.draws ?? 0}–${model.losses ?? 0}`)); baseBody.append(row);
    }
    baseSection.hidden = !free.length; wrap.hidden = !paidOrUnknown.length;
    status.textContent = visible.length ? (allModels.length !== visible.length ? `${visible.length} of ${allModels.length} entrants meet the $${ceiling.toFixed(2)} budget ceiling; free baselines are kept separate and models with unknown costs are excluded.` : '') : 'No entrants in this snapshot match the selected budget and view.';
    drawFrontier(visible.filter(m => !isFree(m) && Number(m.cost) > 0 && Number(m.cost) <= ceiling));
  }
  const svgEl = (tag, attrs = {}) => { const el = document.createElementNS(ns, tag); for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, String(value)); return el; };
  function drawFrontier(models) {
    clear(chartContent); const points = models.filter(m => Number.isFinite(Number(m.cost)) && Number(m.cost) > 0 && Number.isFinite(Number(m.elo)));
    document.getElementById('frontier-empty').hidden = points.length > 0; if (!points.length) return;
    const left = 66, right = 690, top = 22, bottom = 270, costs = points.map(m => Number(m.cost)), elos = points.map(m => Number(m.elo));
    let lo = Math.log10(Math.min(...costs)), hi = Math.log10(Math.max(...costs)); if (lo === hi) { lo -= .5; hi += .5; }
    let ylo = Math.min(...elos), yhi = Math.max(...elos); if (ylo === yhi) { ylo -= 50; yhi += 50; }
    const x = cost => left + (Math.log10(cost) - lo) / (hi - lo) * (right - left), y = elo => bottom - (elo - ylo) / (yhi - ylo) * (bottom - top);
    chartContent.append(svgEl('line', { x1: left, y1: bottom, x2: right, y2: bottom, class: 'axis' }), svgEl('line', { x1: left, y1: top, x2: left, y2: bottom, class: 'axis' }));
    for (let i = 0; i <= 4; i++) {
      const yy = bottom - i * (bottom - top) / 4, label = Math.round(ylo + i * (yhi - ylo) / 4);
      chartContent.append(svgEl('line', { x1: left, y1: yy, x2: right, y2: yy, class: 'gridline' }));
      const t = svgEl('text', { x: left - 9, y: yy + 4, 'text-anchor': 'end', class: 'axis-label' }); t.textContent = String(label); chartContent.append(t);
    }
    for (let i = 0; i <= 4; i++) { const value = 10 ** (lo + (hi - lo) * i / 4), t = svgEl('text', { x: x(value), y: bottom + 20, 'text-anchor': 'middle', class: 'axis-label' }); t.textContent = `$${value < .1 ? value.toFixed(3) : value.toFixed(2)}`; chartContent.append(t); }
    const xlabel = svgEl('text', { x: (left + right) / 2, y: 322, 'text-anchor': 'middle', class: 'axis-label' }); xlabel.textContent = 'USD per game · logarithmic scale'; chartContent.append(xlabel);
    const ylabel = svgEl('text', { x: 15, y: (top + bottom) / 2, transform: `rotate(-90 15 ${(top + bottom) / 2})`, 'text-anchor': 'middle', class: 'axis-label' }); ylabel.textContent = 'Elo'; chartContent.append(ylabel);
    const frontier = points.filter(m => m.frontier === true).sort((a, b) => Number(a.cost) - Number(b.cost));
    if (frontier.length > 1) chartContent.append(svgEl('polyline', { points: frontier.map(m => `${x(Number(m.cost))},${y(Number(m.elo))}`).join(' '), class: 'frontier-line' }));
    for (const model of points) {
      const group = svgEl('g', { class: model.frontier ? 'frontier-point is-frontier' : 'frontier-point', tabindex: '0', role: 'img', 'aria-label': `${model.name || model.id}: Elo ${fmt(model.elo)}, cost $${Number(model.cost).toFixed(3)} per game${model.frontier ? ', on cost frontier' : ''}` });
      group.append(svgEl('circle', { cx: x(Number(model.cost)), cy: y(Number(model.elo)), r: model.frontier ? 7 : 5 })); const title = svgEl('title'); title.textContent = `${model.name || model.id}: ${fmt(model.elo)} Elo, $${Number(model.cost).toFixed(3)} / game${model.frontier ? ' · frontier' : ''}`; group.append(title); chartContent.append(group);
    }
  }
  function updateUrl() { const url = new URL(location.href); for (const [key, value] of params()) url.searchParams.set(key, value); if (!maxCost || Number(budget.value) >= maxCost) url.searchParams.delete('budget'); else url.searchParams.set('budget', budget.value); history.replaceState(null, '', url); }
  async function load() {
    const current = ++generation; status.textContent = 'Loading ranking evidence…';
    const query = new URLSearchParams({ pool, view: select.value }); const requestedSnapshot = new URL(location.href).searchParams.get('snapshot'); if (requestedSnapshot) query.set('snapshot', requestedSnapshot);
    try {
      const response = await fetch(`/api/analytics/v1/rankings?${query}`);
      if (!response.ok) throw new Error(response.status === 409 ? 'This snapshot is stale. Refresh to use the current evidence.' : response.status === 503 ? 'Analytics are temporarily unavailable.' : `Could not load rankings (${response.status}).`);
      const envelope = await response.json(); if (current !== generation) return;
      const data = envelope.data || envelope; snapshot = envelope.snapshot || ''; allModels = data.models || [];
      maxCost = Math.max(0, ...allModels.map(m => Number(m.cost) || 0)); budget.max = String(maxCost || 0); budget.disabled = maxCost <= 0;
      const requestedBudget = new URL(location.href).searchParams.get('budget'); budget.value = String(requestedBudget && Number(requestedBudget) <= maxCost ? Number(requestedBudget) : maxCost);
      budgetValue.value = maxCost && Number(budget.value) < maxCost ? `≤ $${Number(budget.value).toFixed(2)} / game` : 'Any measured cost';
      select.disabled = pool === 'kaggle';
      meta.textContent = `${envelope.stale ? 'STALE · last good cached evidence · ' : ''}${envelope.games ?? '—'} games · ${envelope.pool || pool} pool · ${envelope.view || select.value} view · snapshot ${snapshot ? snapshot.slice(0, 8) : 'current'}${envelope.cutoff ? ` · through ${new Date(envelope.cutoff).toLocaleDateString()}` : ''}${envelope.excluded ? ` · ${envelope.excluded} excluded` : ''}`;
      if (envelope.stale) status.textContent = 'Refresh failed; showing the last good cached snapshot.';
      renderTable(); updateUrl();
    } catch (error) { if (current === generation) status.textContent = `${error.message} Existing leaderboard remains available.`; }
  }
  select.addEventListener('change', load);
  budget.addEventListener('input', () => { budgetValue.value = Number(budget.value) >= maxCost ? 'Any measured cost' : `≤ $${Number(budget.value).toFixed(2)} / game`; renderTable(); updateUrl(); });
  document.querySelectorAll('#analytics-table [data-sort]').forEach(button => button.addEventListener('click', () => {
    const key = button.dataset.sort; if (sortBy === key) sortDirection *= -1; else { sortBy = key; sortDirection = key === 'name' ? 1 : -1; }
    for (const other of document.querySelectorAll('#analytics-table [data-sort]')) other.closest('th').removeAttribute('aria-sort');
    button.closest('th').setAttribute('aria-sort', sortDirection > 0 ? 'ascending' : 'descending'); renderTable();
  }));
  const initial = new URL(location.href).searchParams.get('view');
  if (pool === 'kaggle') select.value = 'overall'; else if (['overall', 'admissible', 'provider_clean', 'instrumented'].includes(initial)) select.value = initial;
  load();
})();
