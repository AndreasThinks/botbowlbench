(() => {
  const api = '/api/analytics/v1', qs = new URLSearchParams(location.search);
  const status = document.getElementById('analytics-status'), aSelect = document.getElementById('compare-a'), bSelect = document.getElementById('compare-b'), results = document.getElementById('compare-results'), budget = document.getElementById('budget'), budgetLabel = document.getElementById('budget-label');
  if (!aSelect || !bSelect) return;
  let models = [], snapshot = '', generation = 0, maxCost = 0, lastGoodKey = '';
  const labelFor = id => models.find(m => m.id === id)?.name || id;
  const query = pairs => new URLSearchParams(pairs).toString();
  const commonParams = () => { const p = new URLSearchParams({ pool: qs.get('pool') || 'main', view: qs.get('view') || 'overall' }); if (snapshot) p.set('snapshot', snapshot); const ceiling = Number(budget.value); if (maxCost && ceiling < maxCost - 1e-9) p.set('budget', String(ceiling)); return p; };
  async function get(url) { const response = await fetch(url, { headers: { Accept: 'application/json' } }); if (!response.ok) { const e = new Error(response.status === 409 ? 'This snapshot is stale. Reload the page to select a current snapshot.' : response.status === 503 ? 'Analytics are temporarily unavailable.' : `Analytics request failed (${response.status}).`); e.status = response.status; throw e; } return response.json(); }
  function updateUrl(a, b) { const next = new URL(location.href), p = commonParams(); next.search = p.toString(); if (a) next.searchParams.set('a', a); if (b) next.searchParams.set('b', b); history.replaceState(null, '', next); }
  function addModelOptions() {
    for (const select of [aSelect, bSelect]) for (const model of models) { const option = document.createElement('option'); option.value = model.id; option.textContent = model.name || model.id; select.append(option); }
  }
  function metricCell(metric) {
    if (!metric || !['ok', 'partial'].includes(metric.status)) return metric?.status === 'missing' ? 'Not recorded' : `Not available${metric?.reason ? ` · ${metric.reason}` : ''}`;
    if (metric.value == null) return `Not available${metric.status === 'partial' ? ' · partial coverage' : ''}`;
    const value = metric.unit === 'rate' ? `${(Number(metric.value) * 100).toFixed(1)}%` : Number(metric.value).toFixed(2);
    const coverage = metric.observed != null && metric.eligible != null ? `${metric.observed}/${metric.eligible} observed` : `${metric.num ?? '—'}/${metric.den ?? '—'}`;
    return `${value}${metric.status === 'partial' ? ' · partial' : ''} (${coverage})${metric.percentile == null ? '' : ` · ${(Number(metric.percentile) * 100).toFixed(1)}% league percentile`}`;
  }
  function fmtDate(value) {
    if (value == null) return '—'; const date = typeof value === 'number' ? new Date(value * 1000) : new Date(value);
    return Number.isNaN(date.getTime()) ? '—' : date.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  }
  function renderDirect(games, args) {
    const body = document.getElementById('direct-games'); body.replaceChildren();
    let wins = 0, draws = 0, losses = 0, homeW = 0, homeD = 0, homeL = 0, awayW = 0, awayD = 0, awayL = 0;
    for (const m of games || []) {
      const isHome = m.home_model === args.a, scoreA = Number(isHome ? m.home_score : m.away_score), scoreB = Number(isHome ? m.away_score : m.home_score);
      const result = scoreA > scoreB ? 'W' : scoreA < scoreB ? 'L' : 'D';
      if (result === 'W') wins++; else if (result === 'L') losses++; else draws++;
      const side = isHome ? [homeW, homeD, homeL] : [awayW, awayD, awayL];
      if (result === 'W') side[0]++; else if (result === 'L') side[2]++; else side[1]++;
      if (isHome) [homeW, homeD, homeL] = side; else [awayW, awayD, awayL] = side;
      const row = document.createElement('tr'), id = m.id;
      const link = document.createElement('a'); link.href = `${args.pool === 'kaggle' ? '/kaggle' : '/match'}/${encodeURIComponent(id)}?${query(args)}`; link.textContent = id;
      const matchCell = document.createElement('td'); matchCell.append(link);
      const home = document.createElement('td'); home.textContent = labelFor(m.home_model);
      const away = document.createElement('td'); away.textContent = labelFor(m.away_model);
      const score = document.createElement('td'); score.textContent = `${m.home_score ?? '—'}–${m.away_score ?? '—'}`;
      const date = document.createElement('td'), time = document.createElement('time'); time.textContent = fmtDate(m.finished_at); if (m.finished_at != null) time.dateTime = typeof m.finished_at === 'number' ? new Date(m.finished_at * 1000).toISOString() : new Date(m.finished_at).toISOString(); date.append(time);
      row.append(matchCell, home, away, score, date); body.append(row);
    }
    document.getElementById('direct-record').textContent = `${wins}–${draws}–${losses} for A across ${(games || []).length} direct games`;
    document.getElementById('direct-side-record').textContent = `Home ${homeW}–${homeD}–${homeL} · away ${awayW}–${awayD}–${awayL} for A`;
    document.getElementById('direct-empty').hidden = (games || []).length > 0;
  }
  function shortSnapshot(value) { return value ? String(value).slice(0, 8) : 'unknown'; }
  async function compare() {
    const a = aSelect.value, b = bSelect.value, token = ++generation;
    updateUrl(a, b);
    if (!a || !b) { results.hidden = true; status.textContent = `Snapshot ${shortSnapshot(snapshot)}. Choose two models to compare.`; return; }
    if (a === b) { results.hidden = true; status.textContent = 'Choose two different models.'; return; }
    const ceiling = Number(budget.value), selected = [models.find(m => m.id === a), models.find(m => m.id === b)].filter(Boolean);
    const over = selected.find(m => m.cost == null || Number(m.cost) > ceiling + 1e-9);
    if (maxCost && ceiling < maxCost - 1e-9 && over) { status.textContent = over.cost == null ? `${over.name || over.id} has no measured per-game cost, so it cannot be verified under this budget.` : `${over.name || over.id} exceeds the $${ceiling.toFixed(2)} per-game budget. Increase the budget or choose another model.`; return; }
    status.textContent = 'Loading comparison…';
    try {
      const args = Object.fromEntries(commonParams()); args.a = a; args.b = b;
      const requestKey = query(args);
      const payload = await get(`${api}/compare?${requestKey}`); if (token !== generation) return;
      if (payload.snapshot !== snapshot) throw new Error('Snapshot changed during comparison. Reload to keep all evidence aligned.');
      if (payload.stale && lastGoodKey === requestKey && !results.hidden) { status.textContent = `STALE · refresh failed · showing last good comparison · snapshot ${shortSnapshot(snapshot)}`; return; }
      const data = payload.data || payload, probability = data.probability;
      const strength = document.getElementById('strength-result');
      strength.textContent = probability == null ? 'Not estimable' : `P(A stronger) ${(Number(probability) * 100).toFixed(1)}%`;
      document.getElementById('strength-note').textContent = probability == null ? 'The models are disconnected in this filtered evidence; no relative strength estimate is available.' : `Estimated probability that ${labelFor(a)} is stronger than ${labelFor(b)}; this is not a single-game win probability.${probability < .5 ? ` Evidence leans toward ${labelFor(b)}.` : probability > .5 ? ` Evidence leans toward ${labelFor(a)}.` : ' The estimate is neutral.'}`;
      document.getElementById('strength-bar-fill').style.width = probability == null ? '50%' : `${Math.max(0, Math.min(100, Number(probability) * 100))}%`;
      document.getElementById('profile-a-name').textContent = labelFor(a); document.getElementById('profile-b-name').textContent = labelFor(b);
      renderDirect(data.direct || [], args);
      const common = data.common || [], list = document.getElementById('common-opponents'); list.replaceChildren();
      for (const opponent of common) { const item = document.createElement('li'); item.textContent = `${labelFor(opponent.id)} · A ${opponent.a_score == null ? '—' : `${(Number(opponent.a_score) / opponent.a_games * 100).toFixed(1)}%`} (${opponent.a_games ?? 0} games) · B ${opponent.b_score == null ? '—' : `${(Number(opponent.b_score) / opponent.b_games * 100).toFixed(1)}%`} (${opponent.b_games ?? 0} games)`; list.append(item); }
      document.getElementById('common-summary').textContent = common.length ? `${common.length} shared opponent${common.length === 1 ? '' : 's'}` : 'No shared opponents in this view.';
      const contrast = document.getElementById('contrast-result');
      contrast.textContent = data.contrast == null ? 'Common-opponent contrast unavailable.' : `A − B mean score per game: ${(Number(data.contrast) * 100).toFixed(1)} percentage points across shared opponents.`;
      const dict = data.dictionary || data.left?.dictionary || {}, left = data.left?.metrics || {}, right = data.right?.metrics || {}, body = document.getElementById('profile-metrics'); body.replaceChildren();
      const keys = new Set([...Object.keys(left), ...Object.keys(right)]);
      for (const key of keys) {
        const row = document.createElement('tr'), definition = dict[key] || {}, heading = document.createElement('th'); heading.scope = 'row'; heading.textContent = definition.label || key.replaceAll('_', ' '); if (definition.definition) heading.title = definition.definition; row.append(heading);
        for (const metrics of [left, right]) { const cell = document.createElement('td'); cell.textContent = metricCell(metrics[key]); row.append(cell); }
        body.append(row);
      }
      if (!keys.size) { const row = document.createElement('tr'), cell = document.createElement('td'); cell.colSpan = 3; cell.textContent = 'No profile metrics are available for this filtered population.'; row.append(cell); body.append(row); }
      status.textContent = `${payload.stale ? 'STALE · showing cached data · ' : ''}Snapshot ${shortSnapshot(payload.snapshot)} · ${payload.games ?? '—'} games · ${payload.view || args.view} · ${payload.excluded ?? 0} excluded`;
      results.hidden = false;
      lastGoodKey = requestKey;
    } catch (error) { if (token === generation) status.textContent = `${error.message} ${results.hidden ? 'No last good comparison is available.' : 'Showing last good comparison.'} Try again later.`; }
  }
  async function init() {
    status.textContent = 'Loading model list…';
    try {
      const args = Object.fromEntries(commonParams()); delete args.snapshot;
      if (qs.has('snapshot')) args.snapshot = qs.get('snapshot');
      const payload = await get(`${api}/rankings?${query(args)}`); snapshot = payload.snapshot;
      const data = payload.data || payload; models = data.models || []; addModelOptions();
      maxCost = Math.max(0, ...models.map(m => Number(m.cost) || 0)); budget.max = String(maxCost); budget.disabled = maxCost <= 0;
      const urlBudget = qs.get('budget'); budget.value = String(urlBudget != null && Number(urlBudget) <= maxCost ? Number(urlBudget) : maxCost);
      budgetLabel.value = maxCost && Number(budget.value) < maxCost ? `≤ $${Number(budget.value).toFixed(2)} / game` : 'Any measured cost';
      aSelect.value = qs.get('a') || ''; bSelect.value = qs.get('b') || '';
      if (aSelect.value && bSelect.value) await compare(); else status.textContent = `${payload.games ?? '—'} games · snapshot ${snapshot}. Choose two models to compare.`;
    } catch (error) { status.textContent = `${error.message} Model selectors could not be loaded.`; }
  }
  aSelect.addEventListener('change', compare); bSelect.addEventListener('change', compare);
  budget.addEventListener('input', () => { budgetLabel.value = Number(budget.value) >= maxCost ? 'Any measured cost' : `≤ $${Number(budget.value).toFixed(2)} / game`; compare(); });
  init();
})();
