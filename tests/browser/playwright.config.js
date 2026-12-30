const path = require('path');
const { defineConfig } = require('@playwright/test');

const repoRoot = path.resolve(__dirname, '../..');
const python = process.env.PYTHON || 'python';
const chrome = process.env.CHROME_BIN || '/usr/bin/google-chrome';

module.exports = defineConfig({
  testDir: '.',
  testMatch: ['analytics.spec.js', 'theme.spec.js', 'catchup.spec.js'],
  workers: 1,
  timeout: 30000,
  use: {
    baseURL: process.env.BOTBOWL_BASE_URL || 'http://127.0.0.1:8766',
    launchOptions: {
      executablePath: chrome,
      ...(process.env.CHROME_NO_SANDBOX === '1' ? { args: ['--no-sandbox'] } : {}),
    },
  },
  webServer: {
    command: `PYTHONPATH=. ${python} tests/browser/fixture_server.py`,
    cwd: repoRoot,
    url: 'http://127.0.0.1:8766/leaderboard',
    reuseExistingServer: false,
    timeout: 30000,
  },
});
