// End-to-end check: loads the unpacked extension in headless Chromium, captures a sample
// snippet through the real popup, then drives the graph UI. Needs a running `tieline serve`.
// Usage: TIELINE_TOKEN=$(tieline token) node scripts/e2e-extension.js [out-dir]
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');
const EXT = path.resolve(__dirname, '..', 'extension');
const OUT = process.argv[2] || fs.mkdtempSync(path.join(require('os').tmpdir(), 'tieline-e2e-'));
const BASE = process.env.TIELINE_URL || 'http://127.0.0.1:8765';
const TOKEN = (process.env.TIELINE_TOKEN || '').trim();
if (!TOKEN) { console.error('set TIELINE_TOKEN (output of `tieline token`)'); process.exit(2); }
(async () => {
  const ctx = await chromium.launchPersistentContext(path.join(OUT, 'profile'), {
    headless: true, channel: 'chromium',
    args: [`--disable-extensions-except=${EXT}`, `--load-extension=${EXT}`],
  });
  let [sw] = ctx.serviceWorkers();
  if (!sw) sw = await ctx.waitForEvent('serviceworker', { timeout: 15000 });
  const extId = sw.url().split('/')[2];
  console.log('extension loaded:', extId);
  const errors = [];

  // options: save token and test connection
  const opt = await ctx.newPage();
  opt.on('pageerror', (e) => errors.push('options: ' + e.message));
  await opt.goto(`chrome-extension://${extId}/options.html`);
  await opt.fill('#serverUrl', BASE);
  await opt.fill('#token', TOKEN);
  await opt.click('#test');
  await opt.waitForFunction(() => document.getElementById('msg').textContent !== '');
  console.log('options test:', await opt.textContent('#msg'));

  // seed a draft the way the context menu does, then open the capture window
  await opt.evaluate(() => chrome.storage.session.set({ draft: {
    url: 'https://news.example.com/acme-hires', title: 'Acme Robotics Inc. names new CTO', kind: 'selection',
    text: 'Acme Robotics Inc. announced that Jane Doe will join as CTO. Jane Doe previously worked with Bob Ray at Globex Holdings LLC. Contact press@acme.io.',
    screenshot: null } }));
  const cap = await ctx.newPage();
  cap.on('pageerror', (e) => errors.push('capture: ' + e.message));
  await cap.goto(`chrome-extension://${extId}/capture.html?draft=1`);
  await cap.waitForSelector('#entities .ent');
  const sugg = await cap.$$eval('#entities .ent .name', (els) => els.map((e) => e.value));
  console.log('suggestions:', sugg.join(' | '));
  // tick all suggestions
  for (const cb of await cap.$$('#entities .ent input[type=checkbox]')) await cb.check();
  await cap.fill('#rtype', 'works_at');
  await cap.selectOption('#rsrc', 'Jane Doe');
  await cap.selectOption('#rdst', 'Acme Robotics Inc');
  await cap.click('#addrel');
  await cap.fill('#note', 'Met at RoboConf 2026');
  await cap.fill('#tags', 'hiring, robotics');
  await cap.screenshot({ path: path.join(OUT, 'capture-popup.png'), fullPage: true });
  await cap.click('#save');
  await cap.waitForFunction(() => /Saved|error/i.test(document.getElementById('msg').textContent), null, { timeout: 5000 }).catch(() => {});
  console.log('save:', await cap.textContent('#msg').catch(() => '(window closed)'));

  // graph UI
  const ui = await ctx.newPage({ });
  ui.on('pageerror', (e) => errors.push('ui: ' + e.message));
  await ui.setViewportSize({ width: 1280, height: 800 });
  await ui.addInitScript((t) => localStorage.setItem('tieline-token', t), TOKEN);
  await ui.goto(BASE + '/');
  await ui.waitForFunction(() => /entities/.test(document.getElementById('status').textContent));
  console.log('ui status:', await ui.textContent('#status'));
  await ui.waitForTimeout(2500);
  await ui.fill('#search', 'Jane Doe');
  await ui.press('#search', 'Enter');
  await ui.dispatchEvent('#search', 'change');
  await ui.waitForSelector('#detail h2');
  await ui.fill('#from', 'Jane Doe'); await ui.fill('#to', 'Bob Ray');
  await ui.click('#findpath');
  await ui.waitForTimeout(800);
  console.log('path:', await ui.textContent('#pathout'));
  await ui.screenshot({ path: path.join(OUT, 'graph-ui.png') });
  console.log('errors:', errors.length ? errors : 'none');
  await ctx.close();
})().catch((e) => { console.error('E2E FAILED', e); process.exit(1); });
