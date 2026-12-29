(() => {
  const id = typeof MODEL_ID === 'undefined' ? null : MODEL_ID, root = document.getElementById('profile-metrics');
  if (!id || !root) return;
  const categories = { attack: /attack|offen|score|pass|advance|touchdown/i, defence: /defen|block|tackle|turnover/i, 'risk discipline': /risk|safe|foul|idle|penalty/i, tools: /tool|call|invalid|monitor/i, recovery: /recover|reroll|turnover|error/i, economy: /cost|token|cache|spend/i };
  const selector = document.getElementById('profile-view'), params = new URLSearchParams(location.search);
  let generation = 0;
  const load = async view => {
    const token = ++generation, query = new URLSearchParams({ pool: params.get('pool') || 'main', view }); if (params.has('snapshot')) query.set('snapshot', params.get('snapshot')); if (params.has('budget')) query.set('budget', params.get('budget'));
    try {
      const response = await fetch(`/api/analytics/v1/models/${encodeURIComponent(id)}?${query}`, { headers: { Accept: 'application/json' } });
      if (!response.ok) throw new Error(response.status === 409 ? 'Snapshot is stale; return to rankings and select the current evidence.' : 'Analytics are unavailable.');
      const envelope = await response.json(); if (token !== generation) return;
      const data = envelope.data || envelope, metrics = data.metrics || {}, dict = data.dictionary || {}, groups = new Map();
      for (const [key, metric] of Object.entries(metrics)) { const category = Object.keys(categories).find(name => categories[name].test(`${key} ${dict[key]?.label || ''}`)) || 'other'; if (!groups.has(category)) groups.set(category, []); groups.get(category).push([key, metric]); }
      root.replaceChildren();
      for (const [category, items] of groups) {
        const section = document.createElement('section'); section.className = 'metric-group'; const heading = document.createElement('h3'); heading.textContent = category; section.append(heading);
        const table = document.createElement('table');
        for (const [key, metric] of items) {
          const row = document.createElement('tr'), head = document.createElement('th'), value = document.createElement('td'); head.scope = 'row'; head.textContent = dict[key]?.label || key.replaceAll('_', ' ');
          const valueText = metric.status === 'missing' ? 'Not recorded' : ['ok', 'partial'].includes(metric.status) && metric.value != null ? `${metric.unit === 'rate' ? `${(Number(metric.value) * 100).toFixed(1)}%` : Number(metric.value).toFixed(2)}${metric.status === 'partial' ? ' · partial' : ''} · ${metric.observed ?? metric.num ?? '—'}/${metric.eligible ?? metric.den ?? '—'}${metric.percentile == null ? '' : ` · ${Number(metric.percentile * 100).toFixed(1)}% league percentile`}` : `Not available${metric.reason ? ` · ${metric.reason}` : ''}`;
          value.textContent = valueText;
          row.append(head, value); table.append(row);
        }
        section.append(table); root.append(section);
      }
      const values = Object.values(metrics), partial = values.filter(m => m.status === 'partial').length, missing = values.filter(m => ['missing', 'unsupported', 'invalid'].includes(m.status)).length;
      document.getElementById('profile-meta').textContent = `${envelope.stale ? 'STALE · last good cached evidence · ' : ''}${envelope.games ?? '—'} games · ${envelope.view || view} view · snapshot ${envelope.snapshot ? envelope.snapshot.slice(0, 8) : 'current'}${envelope.cutoff ? ` · through ${new Date(envelope.cutoff).toLocaleDateString()}` : ''}`;
      document.getElementById('profile-coverage').textContent = `${values.length} metrics · ${partial} partial · ${missing} unavailable. Metric denominators vary; each metric shows its own observed/eligible counts below.`;
      const definitions = document.getElementById('profile-dictionary'); definitions.replaceChildren();
      for (const [key, spec] of Object.entries(dict)) { const term = document.createElement('dt'), desc = document.createElement('dd'); term.textContent = spec.label || key.replaceAll('_', ' '); desc.textContent = `${spec.definition || 'Definition unavailable.'} Unit: ${spec.unit || 'unspecified'}.`; definitions.append(term, desc); }
      if (!Object.keys(metrics).length) root.textContent = 'No profile metrics are available for this model in this view.';
      const next = new URL(location.href); next.searchParams.set('view', view); if (envelope.snapshot) next.searchParams.set('snapshot', envelope.snapshot); history.replaceState(null, '', next);
    } catch (error) { if (token !== generation) return; document.getElementById('profile-meta').textContent = error.message; document.getElementById('profile-coverage').textContent = 'Evidence coverage is unavailable.'; root.textContent = ''; }
  };
  if (selector) { selector.value = ['overall', 'admissible', 'provider_clean'].includes(params.get('view')) ? params.get('view') : 'overall'; selector.addEventListener('change', () => load(selector.value)); }
  load(selector?.value || params.get('view') || 'overall');
})();
