const { test, expect } = require('@playwright/test');
const base = process.env.BOTBOWL_BASE_URL || 'http://127.0.0.1:8766';
for (const mode of ['dark','light']) {
  test(`analytics surfaces follow ${mode} theme`, async ({page}) => {
    await page.emulateMedia({colorScheme:mode});
    for (const path of ['/leaderboard','/data','/compare','/kaggle']) {
      await page.goto(base + path);
      const panel = page.locator('.analytics-inline, .analytics-controls select, .analytics-inline-head select');
      await panel.first().waitFor({state:'attached'});
      for (const theme of [mode, mode === 'dark' ? 'light' : 'dark']) {
        await page.evaluate(t => document.documentElement.dataset.theme=t, theme);
        for (const item of await panel.all()) {
          await expect(item).toHaveCSS('background-color', theme === 'dark' ? 'rgb(16, 17, 16)' : 'rgb(251, 250, 247)');
          await expect(item).toHaveCSS('color', theme === 'dark' ? 'rgb(245, 245, 244)' : 'rgb(17, 17, 17)');
        }
      }
    }
  });
}
