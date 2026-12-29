(() => {
  const init = () => {
  const root = document.getElementById('analytics-drives');
  if (!root) return;
  const matchId = typeof MATCH_ID === 'string' ? MATCH_ID : String(MATCH_ID || '');
  const track = document.getElementById('drive-track'), list = document.getElementById('drive-list');
  const metricText = metric => {
    if (!metric || !['ok', 'partial'].includes(metric.status) || metric.value == null) return metric?.status === 'missing' ? 'Not recorded' : 'Not available';
    const value = metric.unit === 'rate' ? `${(Number(metric.value) * 100).toFixed(1)}%` : Number(metric.value).toFixed(2);
    const coverage = metric.observed != null && metric.eligible != null ? `${metric.observed}/${metric.eligible}` : `${metric.num ?? '—'}/${metric.den ?? '—'}`;
    return `${value}${metric.status === 'partial' ? ' · partial' : ''} · ${coverage}`;
  };
  const renderMetrics = (data) => {
    const root = document.getElementById('match-metrics'), dictionary = data.dictionary || {}, ids = new Set([...Object.keys(data.home || {}), ...Object.keys(data.away || {})]);
    if (!ids.size) { root.textContent = 'No per-side metrics are available for this match.'; return; }
    const table = document.createElement('table'), head = document.createElement('thead'), header = document.createElement('tr');
    for (const text of ['Measure', 'Home', 'Away']) { const th = document.createElement('th'); th.scope = 'col'; th.textContent = text; header.append(th); }
    head.append(header); table.append(head); const body = document.createElement('tbody');
    for (const id of ids) { const def = dictionary[id] || {}, row = document.createElement('tr'), label = document.createElement('th'); label.scope = 'row'; label.textContent = def.label || id.replaceAll('_', ' '); if (def.definition) label.title = def.definition; row.append(label);
      for (const side of ['home', 'away']) { const cell = document.createElement('td'); cell.textContent = metricText(data[side]?.[id]); row.append(cell); } body.append(row); }
    table.append(body); root.replaceChildren(table);
  };
  const jump = (frame) => {
    const range = document.getElementById('p-range');
    if (!range || range.disabled) return;
    const target = Math.max(0, Math.min(Number(frame) || 0, Number(range.max) || 0));
    range.value = String(target);
    range.dispatchEvent(new Event('input', { bubbles: true }));
    location.hash = `f=${target}`;
  };
  const params = new URLSearchParams(location.search); params.set('pool', typeof KAGGLE !== 'undefined' && KAGGLE ? 'kaggle' : 'main');
  fetch(`/api/analytics/v1/matches/${encodeURIComponent(matchId)}?${params.toString()}`)
    .then(response => { if (!response.ok) throw new Error('unavailable'); return response.json(); })
    .then(envelope => {
      const data = envelope.data || envelope;
      const phaseStatus = data.status || data.manifest?.status;
      if (data.resolved === false || ['live', 'running', 'queued', 'pending'].includes(phaseStatus)) return;
      renderMetrics(data);
      const drives = data.drives || [];
      document.getElementById('drive-summary').textContent = `${drives.length} recorded phases · snapshot ${(envelope.snapshot || 'current').slice(0, 8)} · drives are descriptive, not a tactical grade.`;
      for (const [index, drive] of drives.entries()) {
        const start = Number(drive.start) || 0, end = Math.max(start, Number(drive.end) || start);
        const segment = document.createElement('button'); segment.type = 'button'; segment.className = `drive-segment ${drive.side === 'home' ? 'home' : drive.side === 'away' ? 'away' : 'loose'}`;
        segment.style.flexGrow = String(Math.max(1, end - start + 1));
        const summary = `Phase ${index + 1}: ${drive.side || 'unknown side'}, half ${drive.half ?? 'unknown'}, frames ${start} to ${end}, ${drive.reason || 'unclassified'}`;
        segment.setAttribute('aria-label', `${summary}. Jump to frame ${start}.`); segment.title = summary; segment.textContent = String(index + 1);
        segment.addEventListener('click', () => jump(start)); track.append(segment);
        const item = document.createElement('li'), button = document.createElement('button'); button.type = 'button'; button.className = 'drive-link'; button.textContent = summary; button.addEventListener('click', () => jump(start)); item.append(button); list.append(item);
      }
      root.hidden = false;
    }).catch(() => { /* Match replay remains complete if analytics storage is missing. */ });
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true }); else init();
})();
