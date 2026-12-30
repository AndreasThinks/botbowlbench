const { test, expect } = require('@playwright/test');

const match = { id: 'catchup-match', status: 'running', home_name: 'Home', away_name: 'Away', home_model: 'h', away_model: 'a', home_score: 0, away_score: 0, frames: 4 };

test('plays the recorded scoring sequence before joining live', async ({page}) => {
  const dir = process.env.BB_CATCHUP_FIXTURE;
  test.skip(!dir, 'Set BB_CATCHUP_FIXTURE to the directory containing frames 363-366 of 97b75790-7668-445d-b734-b43afa626d03');
  const errors = [];
  page.on('pageerror', err => errors.push(err.message));
  await page.route('**/api/matches/catchup-match', r => r.fulfill({json:{...match,frames:0}}));
  await page.route('**/api/matches/catchup-match/events?**', r => r.fulfill({json:[]}));
  await page.route('**/api/matches/catchup-match/timeline', r => r.fulfill({json:{frames:367,live:true}}));
  await page.route('**/api/matches/catchup-match/frames/**', r => r.fulfill({path:`${dir}/${r.request().url().split('/').pop()}.json`,contentType:'application/json'}));
  await page.route('**/api/matches/catchup-match/state', r => r.fulfill({path:`${dir}/366.json`,contentType:'application/json',headers:{ETag:'"goal"'}}));
  await page.goto('/fixture/replay/catchup-match', {waitUntil:'domcontentloaded'});
  const badge = page.locator('.st-centre .badge');
  await expect(badge).toContainText('CATCHING UP');
  await expect(page.locator('.st-score .away')).toHaveText('1');
  await expect(page.locator('.st-score .away')).toHaveText('2');
  await expect(badge).toHaveText('● LIVE');
  expect(errors).toEqual([]);
});

test('uses live timeline even when saved frame count is zero and fails back to live', async ({page}) => {
  const requests = [];
  await page.route('**/api/matches/catchup-match', r=>r.fulfill({json:{...match,frames:0}}));
  await page.route('**/api/matches/catchup-match/events?**', r=>r.fulfill({json:[]}));
  await page.route('**/api/matches/catchup-match/timeline', r=>r.fulfill({json:{frames:100,live:true}}));
  await page.route('**/api/matches/catchup-match/frames/**', r=>{requests.push(r.request().url().split('/').pop());return r.fulfill({status:404});});
  await page.route('**/api/matches/catchup-match/state', r=>{requests.push('live');return r.fulfill({status:503});});
  await page.goto('/fixture/replay/catchup-match');
  await expect.poll(()=>requests).toContain('live');
  expect(requests).toContain('96');
  await expect(page.locator('#board-note')).toContainText('Live');
});

test('running match skips catch-up with reduced motion and resumes live polling', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const frames = [];
  await page.route('**/api/matches/catchup-match', route => route.fulfill({ json: match }));
  await page.route('**/api/matches/catchup-match/events?**', route => route.fulfill({ json: [] }));
  let stateRequests = 0;
  await page.route('**/api/matches/catchup-match/state', route => { stateRequests++; return route.fulfill({ status: 500, body: 'fixture state unavailable' }); });
  await page.route('**/api/matches/catchup-match/frames/**', route => { frames.push(route.request().url()); return route.fulfill({ status: 500 }); });
  await page.goto('/fixture/replay/catchup-match');
  await expect(page.locator('#board-note')).toContainText('Live');
  await expect.poll(() => stateRequests).toBeGreaterThan(0);
  expect(frames).toHaveLength(0);
});

test('finished match keeps the replay player and exact hash seek', async ({ page }) => {
  await page.route('**/api/matches/catchup-match', route => route.fulfill({ json: { ...match, status: 'completed', frames: 5, winner: 'draw' } }));
  await page.route('**/api/matches/catchup-match/events?**', route => route.fulfill({ json: [] }));
  await page.route('**/api/matches/catchup-match/timeline', route => route.fulfill({ json: { frames: 5, points: Array.from({ length: 5 }, (_, i) => ({ i, ts: i + 1, half: 1, side: 'home', ht: i + 1, at: 1, hs: 0, as: 0 })) } }));
  await page.route('**/api/matches/catchup-match/frames/**', route => route.fulfill({ json: {} }));
  await page.goto('/fixture/replay/catchup-match#f=3');
  await expect(page.locator('#player')).toBeVisible();
  await expect(page.locator('#p-range')).toHaveValue('3');
  await expect(page.locator('#p-pos')).toContainText('4/5');
});
