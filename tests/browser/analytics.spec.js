const { test, expect } = require('@playwright/test');

const base = process.env.BOTBOWL_BASE_URL || 'http://127.0.0.1:8766';
const models = [
  { id: 'alpha', name: 'Alpha', elo: 1320, lo: 1260, hi: 1380, played: 18, wins: 12, draws: 2, losses: 4, rank_lo: 1, rank_hi: 3, top1: 0.42, top3: 0.83, top5: 0.96, cost: 1, cost_games: 12, frontier: true },
  { id: 'beta', name: 'Beta', elo: 1290, lo: 1190, hi: 1390, played: 8, wins: 4, draws: 2, losses: 2, rank_lo: 2, rank_hi: 6, top1: 0.30, top3: 0.68, top5: 0.86, cost: 5, cost_games: 8, frontier: false },
  { id: 'provisional', name: 'Provisional', elo: 1250, lo: 1100, hi: 1400, played: 2, wins: 1, draws: 0, losses: 1, rank_lo: null, rank_hi: null, top1: null, top3: null, top5: null, cost: 2, cost_games: 2, frontier: false },
  { id: 'baseline', name: 'Free baseline', elo: 1200, lo: 1150, hi: 1250, played: 20, wins: 5, draws: 5, losses: 10, rank_lo: 3, rank_hi: 5, top1: 0.1, top3: 0.4, top5: 0.8, cost: 0, cost_games: 20, frontier: false },
  { id: 'uncosted', name: 'Uncosted model', elo: 1180, lo: 1120, hi: 1240, played: 6, wins: 3, draws: 1, losses: 2, rank_lo: 3, rank_hi: 7, top1: 0.08, top3: 0.34, top5: 0.7, cost: null, cost_games: 0, frontier: false },
];
const rankings = (view = 'overall', pool = 'main') => ({ snapshot: 'snap-fixture', cutoff: '2026-12-28T00:00:00+00:00', games: 48, total: 50, excluded: 2, pool, view, data: { models } });

async function mockLegacy(page) {
  await page.route('**/api/leaderboard', route => route.fulfill({ json: { models: [], matches: 0 } }));
}
async function mockRankings(page) {
  await page.route('**/api/analytics/v1/rankings?**', route => {
    const url = new URL(route.request().url());
    route.fulfill({ json: rankings(url.searchParams.get('view') || 'overall', url.searchParams.get('pool') || 'main') });
  });
}

test.describe('analytics UI contract', () => {
  test('legacy leaderboard stays first; analytics expands into a sortable, budget-filtered frontier', async ({ page }) => {
    await mockLegacy(page); await mockRankings(page);
    await page.goto(`${base}/leaderboard`);
    await expect(page.getByRole('heading', { name: /^Leaderboard$/i })).toBeVisible();
    const details = page.locator('#analytics-disclosure');
    await expect(details).toBeVisible();
    expect(await details.evaluate(el => el.open)).toBe(false);
    const legacy = page.locator('#lb');
    expect(await legacy.evaluate(el => el.getBoundingClientRect().top)).toBeLessThan(await details.evaluate(el => el.getBoundingClientRect().top));
    await details.locator('summary').click();
    const view = page.getByLabel('Analytics view');
    await expect(view.locator('option')).toContainText(['Overall', 'Admissible', 'Provider-clean', 'Instrumented']);
    const instrumentedResponse = page.waitForResponse(response => response.url().includes('/api/analytics/v1/rankings?') && new URL(response.url()).searchParams.get('view') === 'instrumented');
    await view.selectOption('instrumented'); await instrumentedResponse;
    await expect(page).toHaveURL(/view=instrumented/);
    await expect(page.getByRole('img', { name: /model elo versus cost/i })).toBeVisible();
    await expect(page.getByRole('row', { name: /Provisional/ })).toBeVisible();
    await expect(page.getByRole('row', { name: /Uncosted model/ })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Free baselines' })).toBeVisible();
    const budget = page.getByLabel('Maximum measured USD cost per game');
    await expect(budget).toHaveValue('5');
    await budget.fill('5');
    await expect(page.getByRole('row', { name: /Beta/ })).toBeVisible();
    await page.getByRole('button', { name: /games/i }).click();
    await expect(page.locator('#analytics-table th[aria-sort]')).toHaveAttribute('aria-sort', 'descending');
    await budget.fill('1');
    await expect(page.locator('#analytics-rankings')).not.toContainText('Beta');
    await expect(page.locator('#analytics-rankings')).toContainText('Alpha');
    await expect(page.locator('#baseline-rankings')).toContainText('Free baseline');
    await expect(page.getByRole('link', { name: 'Alpha' })).toHaveAttribute('href', /view=instrumented.*snapshot=snap-fixture.*budget=1/);
    await expect(page).toHaveURL(/budget=1/);
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  });

  test('Kaggle analytics is overall-only and does not link to main model profiles', async ({ page }) => {
    await mockRankings(page);
    await page.route('**/api/kaggle/ratings', route => route.fulfill({ json: { models: [], games: 0 } }));
    await page.route('**/api/kaggle/games', route => route.fulfill({ json: { games: [] } }));
    await page.goto(`${base}/kaggle`);
    await page.locator('#analytics-disclosure summary').click();
    await expect(page.getByLabel('Analytics view').locator('option')).toHaveCount(1);
    await expect(page.locator('#analytics-rankings a[href^="/models/"]')).toHaveCount(0);
    await expect(page.locator('#baseline-rankings a[href^="/models/"]')).toHaveCount(0);
  });

  test('comparison supports no-head-to-head, pinned snapshot and shareable selectors', async ({ page }) => {
    await page.route('**/api/analytics/v1/rankings?**', route => route.fulfill({ json: rankings() }));
    const comparedSnapshots = [];
    await page.route('**/api/analytics/v1/compare?**', route => { comparedSnapshots.push(new URL(route.request().url()).searchParams.get('snapshot')); return route.fulfill({ json: { snapshot: 'snap-fixture', games: 48, excluded: 2, view: 'overall', data: { a: 'alpha', b: 'beta', probability: 0.5, direct: [], common: [{ id: 'gamma', a_games: 1, b_games: 1, a_score: 0.75, b_score: 0.5 }], contrast: 0.25, left: { metrics: {} }, right: { metrics: {} } } } }); });
    await page.goto(`${base}/compare`);
    const first = page.getByLabel('First model'), second = page.getByLabel('Second model');
    await expect.poll(() => first.locator('option').count()).toBe(models.length + 1);
    await first.selectOption('alpha'); await second.selectOption('beta');
    const budget = page.getByLabel('Maximum measured USD cost per game');
    await budget.fill('2');
    await expect(page.getByText(/Beta exceeds the \$2\.00 per-game budget/)).toBeVisible();
    await budget.fill('5');
    await expect(page.getByText('No direct games between these models.')).toBeVisible();
    await expect(page.getByText(/P\(A stronger\) 50\.0%/)).toBeVisible();
    await expect(page.getByText(/no relative strength estimate|neutral/i)).toBeVisible();
    await expect(page).toHaveURL(/a=alpha.*b=beta.*snapshot=snap-fixture|snapshot=snap-fixture.*a=alpha.*b=beta/);
    expect(comparedSnapshots.length).toBeGreaterThan(0);
    expect(comparedSnapshots.every(value => value === 'snap-fixture')).toBeTruthy();
  });

  test('comparison shows neutral probability wording and linked, dated direct games', async ({ page }) => {
    await page.route('**/api/analytics/v1/rankings?**', route => route.fulfill({ json: rankings() }));
    await page.route('**/api/analytics/v1/compare?**', route => route.fulfill({ json: { snapshot: 'snap-fixture', games: 48, excluded: 2, view: 'overall', data: { a: 'alpha', b: 'beta', probability: 0.42, direct: [{ id: 'g-1', home_model: 'alpha', away_model: 'beta', home_score: 2, away_score: 1, finished_at: 1798416000 }], common: [{ id: 'gamma', a_games: 4, b_games: 3, a_score: 3, b_score: 1.5 }, { id: 'delta', a_games: 2, b_games: 1, a_score: 1, b_score: 0.5 }], contrast: 0.125, left: { metrics: {} }, right: { metrics: {} } } } }));
    await page.goto(`${base}/compare`);
    await page.getByLabel('First model').selectOption('alpha'); await page.getByLabel('Second model').selectOption('beta');
    await expect(page.getByText(/P\(A stronger\) 42\.0%/)).toBeVisible();
    await expect(page.getByText(/Evidence leans toward Beta/)).toBeVisible();
    await expect(page.getByRole('link', { name: 'g-1' })).toHaveAttribute('href', /\/match\/g-1\?.*snapshot=snap-fixture/);
    await expect(page.getByText(/1–0–0 for A/)).toBeVisible();
    await expect(page.getByText(/home 1–0–0.*away 0–0–0/i)).toBeVisible();
    await expect(page.locator('#common-opponents')).toContainText('A 75.0% (4 games) · B 50.0% (3 games)');
    await expect(page.getByText(/12\.5 percentage points/)).toBeVisible();
    await expect(page.locator('#direct-games time')).not.toHaveText('—');
  });

  test('disconnected matchup is explicitly not estimable', async ({ page }) => {
    await page.route('**/api/analytics/v1/rankings?**', route => route.fulfill({ json: rankings() }));
    await page.route('**/api/analytics/v1/compare?**', route => route.fulfill({ json: { snapshot: 'snap-fixture', games: 2, excluded: 0, view: 'overall', data: { a: 'provisional', b: 'beta', probability: null, direct: [], common: [], contrast: null, left: { metrics: {} }, right: { metrics: {} } } } }));
    await page.goto(`${base}/compare`);
    await page.getByLabel('First model').selectOption('provisional'); await page.getByLabel('Second model').selectOption('beta');
    await expect(page.getByText('Not estimable')).toBeVisible();
    await expect(page.getByText(/disconnected in this filtered evidence/)).toBeVisible();
    await expect(page.getByText(/favoured/)).toHaveCount(0);
  });

  test('stale compare envelope warns while retaining the last good comparison', async ({ page }) => {
    await page.route('**/api/analytics/v1/rankings?**', route => route.fulfill({ json: rankings() }));
    let requests = 0;
    await page.route('**/api/analytics/v1/compare?**', route => {
      requests += 1;
      const probability = requests === 1 ? 0.6 : 0.4;
      return route.fulfill({ json: { snapshot: 'snap-fixture', stale: requests > 1, games: 48, view: 'overall', data: { a: 'alpha', b: 'beta', probability, direct: [], common: [], contrast: null, left: { metrics: {} }, right: { metrics: {} } } } });
    });
    await page.goto(`${base}/compare`);
    await page.getByLabel('First model').selectOption('alpha'); await page.getByLabel('Second model').selectOption('beta');
    await expect(page.getByText(/P\(A stronger\) 60\.0%/)).toBeVisible();
    await page.getByLabel('Maximum measured USD cost per game').fill('5');
    await expect(page.getByText(/P\(A stronger\) 60\.0%/)).toBeVisible();
    await expect(page.locator('#analytics-status')).toContainText(/STALE.*last good/i);
  });
  test('model profile groups measures and exposes dictionary definitions and metric coverage', async ({ page }) => {
    await page.route('**/api/leaderboard', route => route.fulfill({ json: { models: [{ id: 'alpha', name: 'Alpha' }] } }));
    await page.route('**/api/models/alpha', route => route.fulfill({ json: { model: { id: 'alpha', name: 'Alpha', provider: 'openrouter', model: 'fixture' }, elo: { elo: 1320, history: [] }, elo_ci: { lo: 1260, hi: 1380 }, stats: { played: 1, wins: 1, draws: 0, losses: 0, style: {}, sums: {} }, about: {}, setup: null, health: {}, head_to_head: [], recent: [], reflections: [], messages: [] } }));
    await page.route('**/api/analytics/v1/models/alpha?**', route => route.fulfill({ json: { snapshot: 'snap-fixture', cutoff: '2026-12-28T00:00:00+00:00', games: 10, view: 'overall', data: { metrics: { safe_first_rate: { value: 0.75, num: 3, den: 4, observed: 3, eligible: 4, status: 'partial', unit: 'rate' } }, dictionary: { safe_first_rate: { label: 'Safe-first rate', definition: 'Share of attempts taken in safe order.', unit: 'rate' } } } } }));
    await page.goto(`${base}/fixture/model/alpha?view=overall`);
    await expect(page.getByRole('heading', { name: 'Evidence profile' })).toBeVisible();
    await expect(page.getByText('risk discipline', { exact: true })).toBeVisible();
    await expect(page.getByText('75.0% · partial · 3/4')).toBeVisible();
    await page.getByText('Metric dictionary and definitions').click();
    await expect(page.getByText('Share of attempts taken in safe order. Unit: rate.')).toBeVisible();
    await expect(page.getByText(/1 partial/)).toBeVisible();
  });

  test('drive controls seek to the exact replay frame and preserve native replay controls', async ({ page }) => {
    await page.route('**/api/matches/fixture-match', route => route.fulfill({ json: { id: 'fixture-match', status: 'completed', home_name: 'Home', away_name: 'Away', home_model: 'alpha', away_model: 'beta', home_score: 1, away_score: 0, winner: 'home', frames: 5, home_stats: {}, away_stats: {} } }));
    await page.route('**/api/matches/fixture-match/events?**', route => route.fulfill({ json: [] }));
    await page.route('**/api/matches/fixture-match/timeline', route => route.fulfill({ json: { live: false, frames: 5, points: Array.from({ length: 5 }, (_, i) => ({ i, ts: i + 1, half: 1, side: 'home', ht: i + 1, at: 1, hs: i >= 3 ? 1 : 0, as: 0 })) } }));
    await page.route('**/api/matches/fixture-match/frames/**', route => route.fulfill({ json: {} }));
    await page.route('**/api/analytics/v1/matches/fixture-match?**', route => route.fulfill({ json: { snapshot: 'snap-fixture', data: { resolved: true, home: { safe_first_rate: { value: 0.75, num: 3, den: 4, status: 'partial', unit: 'rate' } }, away: { safe_first_rate: { value: 0.5, num: 1, den: 2, status: 'ok', unit: 'rate' } }, dictionary: { safe_first_rate: { label: 'Safe-first rate', definition: 'Share of safe first actions.', unit: 'rate' } }, issues: [], drives: [{ start: 3, end: 4, side: 'home', half: 1, reason: 'touchdown', sequence: 1, drive: 1 }] } } }));
    await page.goto(`${base}/fixture/replay/fixture-match`);
    const drive = page.getByRole('button', { name: /Phase 1: home.*Jump to frame 3/i });
    await expect(drive).toBeVisible(); await drive.click();
    await expect(page.locator('#p-range')).toHaveValue('3');
    await expect(page).toHaveURL(/#f=3$/);
    await expect(page.getByRole('button', { name: 'Step forward' })).toBeVisible();
    await expect(page.getByText(/Home.*Safe-first rate.*75.0%/i)).toBeVisible();
    await expect(page.getByText(/Away.*Safe-first rate.*50.0%/i)).toBeVisible();
  });

  test('disabled analytics leaves the legacy page visible and no-data analytics are explicit', async ({ page }) => {
    await mockLegacy(page);
    await page.goto(`${base}/fixture/no-analytics`);
    await expect(page.locator('#lb')).toBeVisible();
    await expect(page.locator('#analytics-disclosure')).toHaveCount(0);
    await mockRankings(page);
    await page.route('**/api/analytics/v1/rankings?**', route => route.fulfill({ json: { ...rankings(), games: 0, total: 0, data: { models: [] } } }));
    await page.goto(`${base}/leaderboard`);
    await page.locator('#analytics-disclosure summary').click();
    await expect(page.getByText(/No entrants in this snapshot match the selected budget and view/i)).toBeVisible();
  });
});
