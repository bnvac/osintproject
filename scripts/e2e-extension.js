// End-to-end check in headless Chromium against a running `tieline serve`:
//   onboarding + sample data, extension options, capture with photos (file picker, a rotated
//   phone JPEG with GPS text in EXIF), right-click image capture (download and crop fallback),
//   profile photo upload in the graph UI. Fails loudly on any page error or broken assertion.
// Usage: TIELINE_TOKEN=$(tieline token) [TIELINE_URL=http://127.0.0.1:8765] node scripts/e2e-extension.js [out-dir]
const { chromium } = require('playwright');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');

const EXT = path.resolve(__dirname, '..', 'extension');
const OUT = process.argv[2] || fs.mkdtempSync(path.join(os.tmpdir(), 'tieline-e2e-'));
const BASE = process.env.TIELINE_URL || 'http://127.0.0.1:8765';
const TOKEN = (process.env.TIELINE_TOKEN || '').trim();
if (!TOKEN) { console.error('set TIELINE_TOKEN (output of `tieline token`)'); process.exit(2); }

const ok = (cond, msg) => { if (!cond) throw new Error('ASSERT: ' + msg); console.log('  ✓ ' + msg); };

// Insert an EXIF APP1 (orientation + a description carrying fake GPS text) after SOI.
function withExif(jpeg, orientation, secret) {
  const desc = Buffer.from(secret + '\0', 'latin1');
  const tiff = Buffer.alloc(38 + desc.length);
  tiff.write('MM\0*', 0, 'latin1'); tiff.writeUInt32BE(8, 4); tiff.writeUInt16BE(2, 8);
  tiff.writeUInt16BE(0x010e, 10); tiff.writeUInt16BE(2, 12); tiff.writeUInt32BE(desc.length, 14); tiff.writeUInt32BE(38, 18);
  tiff.writeUInt16BE(0x0112, 22); tiff.writeUInt16BE(3, 24); tiff.writeUInt32BE(1, 26); tiff.writeUInt16BE(orientation, 30);
  tiff.writeUInt32BE(0, 34); desc.copy(tiff, 38);
  const payload = Buffer.concat([Buffer.from('Exif\0\0', 'latin1'), tiff]);
  const seg = Buffer.alloc(4); seg.writeUInt16BE(0xffe1, 0); seg.writeUInt16BE(payload.length + 2, 2);
  return Buffer.concat([jpeg.subarray(0, 2), seg, payload, jpeg.subarray(2)]);
}

async function api(p, opts = {}) {
  const r = await fetch(BASE + p, { ...opts, headers: { Authorization: 'Bearer ' + TOKEN, 'Content-Type': 'application/json' } });
  return opts.raw ? r : r.json();
}

(async () => {
  const errors = [];
  const ctx = await chromium.launchPersistentContext(path.join(OUT, 'profile'), {
    headless: true, channel: 'chromium',
    args: [`--disable-extensions-except=${EXT}`, `--load-extension=${EXT}`],
  });
  const watch = (page, name) => page.on('pageerror', (e) => errors.push(`${name}: ${e.message}`));

  // A local "website" with a photo, served from a second origin (no CORS headers).
  const helper = await ctx.newPage(); watch(helper, 'helper');
  await helper.setContent('<canvas id=c width=80 height=40></canvas>');
  const jpegB64 = await helper.evaluate(() => {
    const c = document.getElementById('c'), g = c.getContext('2d');
    g.fillStyle = '#e33'; g.fillRect(0, 0, 40, 40); g.fillStyle = '#33e'; g.fillRect(40, 0, 40, 40);
    return c.toDataURL('image/jpeg', 0.9).split(',')[1];
  });
  const plainJpeg = Buffer.from(jpegB64, 'base64');                         // 80x40, red left / blue right
  const phoneJpeg = withExif(plainJpeg, 6, 'GPS 42.1234,-71.5678 secret');   // displays rotated: 40x80
  fs.writeFileSync(path.join(OUT, 'phone.jpg'), phoneJpeg);
  const site = http.createServer((req, res) => {
    if (req.url === '/photo.jpg') { res.writeHead(200, { 'Content-Type': 'image/jpeg' }); return res.end(plainJpeg); }
    res.writeHead(200, { 'Content-Type': 'text/html' });
    res.end('<h1>Team</h1><figure><img src="/photo.jpg" alt="Jane Doe headshot" width="160" height="80"><figcaption>Jane Doe, CTO</figcaption></figure>');
  });
  await new Promise((r) => site.listen(0, '127.0.0.1', r));
  const siteUrl = `http://localhost:${site.address().port}`;

  let [sw] = ctx.serviceWorkers();
  if (!sw) sw = await ctx.waitForEvent('serviceworker', { timeout: 15000 });
  const extId = sw.url().split('/')[2];
  console.log('extension', extId);

  // 1. Graph UI first run: token screen, empty state, sample data.
  console.log('first run');
  const ui = await ctx.newPage(); watch(ui, 'ui');
  await ui.setViewportSize({ width: 1280, height: 800 });
  await ui.goto(BASE + '/');
  await ui.waitForSelector('#ob-token:not([hidden])');
  ok(true, 'token screen shown instead of a prompt()');
  await ui.screenshot({ path: path.join(OUT, '1-onboard-token.png') });
  await ui.fill('#tokeninput', 'wrong'); await ui.click('#tokensave');
  await ui.waitForFunction(() => document.getElementById('tokenmsg').textContent.length > 0);
  ok((await ui.textContent('#tokenmsg')).includes('rejected'), 'bad token rejected with a clear message');
  await ui.fill('#tokeninput', TOKEN); await ui.click('#tokensave');
  await ui.waitForSelector('#ob-empty:not([hidden])');
  await ui.screenshot({ path: path.join(OUT, '2-onboard-empty.png') });
  await ui.click('#trysample');
  await ui.waitForFunction(() => /entities/.test(document.getElementById('status').textContent) && document.getElementById('onboard').hidden);
  await ui.waitForSelector('#clearsample:not([hidden])');
  ok(true, 'sample graph loaded: ' + await ui.textContent('#status'));
  await ui.waitForTimeout(2500);
  await ui.screenshot({ path: path.join(OUT, '3-sample-graph.png') });
  ui.once('dialog', (d) => d.accept());
  await ui.click('#clearsample');
  await ui.waitForSelector('#ob-empty:not([hidden])');
  ok(true, 'sample data cleared, back to empty state');

  // 2. Extension options.
  console.log('extension');
  const opt = await ctx.newPage(); watch(opt, 'options');
  await opt.goto(`chrome-extension://${extId}/options.html`);
  await opt.fill('#serverUrl', BASE); await opt.fill('#token', TOKEN); await opt.click('#test');
  await opt.waitForFunction(() => document.getElementById('msg').textContent !== '');
  ok((await opt.textContent('#msg')) === 'Connected.', 'options connect');

  // 3. Right-click image capture helpers, run inside the real service worker.
  const tab = await ctx.newPage(); watch(tab, 'site');
  await tab.goto(siteUrl);
  const fetched = await sw.evaluate((u) => fetchAsDataUrl(u).then((d) => d.slice(0, 23)), siteUrl + '/photo.jpg');
  ok(fetched === 'data:image/jpeg;base64,', 'image download path (same-origin with tab / allowed host)');
  const tabId = await sw.evaluate(async (u) => (await chrome.tabs.query({})).find((t) => t.url && t.url.startsWith(u)).id, siteUrl);
  const info = await sw.evaluate(([id, u]) => imageInfo(id, 0, u), [tabId, siteUrl + '/photo.jpg']);
  ok(info && info.alt === 'Jane Doe headshot' && info.caption === 'Jane Doe, CTO' && info.rect.w === 160, 'image alt, caption and on-screen rect found');
  // Crop fallback: crop the page screenshot to the image rect.
  const pageShot = 'data:image/png;base64,' + (await tab.screenshot()).toString('base64');

  // 4. Capture window with a right-clicked image (crop path) + a phone photo via file picker.
  await opt.evaluate(([shot, rect, src]) => chrome.storage.session.set({ draft: {
    url: 'https://news.example.com/acme-hires', title: 'Acme Robotics Inc. names new CTO', kind: 'image',
    text: 'Acme Robotics Inc. announced that Jane Doe will join as CTO. She previously worked with Bob Ray.',
    images: [{ data: shot, role: 'photo', source_url: src, crop: { ...rect, dpr: 1 } }] } }),
    [pageShot, info.rect, siteUrl + '/photo.jpg']);
  const cap = await ctx.newPage(); watch(cap, 'capture');
  await cap.setViewportSize({ width: 480, height: 1000 });
  await cap.goto(`chrome-extension://${extId}/capture.html?draft=1`);
  await cap.waitForSelector('#photos .photo img');
  const cropped = await cap.$eval('#photos .photo img', (i) => [i.naturalWidth, i.naturalHeight]);
  ok(cropped[0] === 160 && cropped[1] === 80, `crop fallback produced the image region (${cropped.join('x')})`);
  await cap.setInputFiles('#file', path.join(OUT, 'phone.jpg'));
  await cap.waitForFunction(() => document.querySelectorAll('#photos .photo').length === 2);
  const rotated = await cap.$$eval('#photos .photo img', (els) => [els[1].naturalWidth, els[1].naturalHeight]);
  ok(rotated[0] === 40 && rotated[1] === 80, `phone photo rotation baked in by canvas (${rotated.join('x')})`);
  await cap.waitForSelector('#entities .ent');
  for (const row of await cap.$$('#entities .ent')) {
    const name = await row.$eval('.name', (e) => e.value);
    if (['Jane Doe', 'Acme Robotics Inc', 'Bob Ray'].includes(name)) await (await row.$('input[type=checkbox]')).check();
  }
  await cap.selectOption('#rsrc', 'Jane Doe'); await cap.fill('#rtype', 'works_at'); await cap.selectOption('#rdst', 'Acme Robotics Inc');
  await cap.click('#addrel');
  const subject = await cap.$$('#photos .photo select:nth-of-type(2)');
  await subject[0].selectOption('Jane Doe');
  await cap.screenshot({ path: path.join(OUT, '4-capture-photos.png'), fullPage: true });
  await cap.click('#save');
  await cap.waitForFunction(() => /Saved|error|failed/i.test(document.getElementById('msg').textContent), null, { timeout: 8000 }).catch(() => {});
  const saved = await cap.textContent('#msg').catch(() => 'Saved (window closed)');
  ok(/Saved/.test(saved) && /2 images/.test(saved), 'capture saved: ' + saved);

  // 5. Server side: photos stored, metadata gone, profile photo set.
  const graph = await api('/api/graph');
  const jane = graph.nodes.find((n) => n.name === 'Jane Doe');
  ok(jane && jane.photo_image_id, 'Jane Doe has a profile photo');
  const ent = await api('/api/entities/' + jane.id);
  ok(ent.images.length === 2, 'both images attached to her source');
  for (const im of ent.images) {
    const raw = Buffer.from(await (await api('/api/images/' + im.id, { raw: true })).arrayBuffer());
    ok(!raw.includes('42.1234') && !raw.includes('Exif'), `image ${im.id} (${im.mime}) has no EXIF/GPS`);
  }

  // 6. Graph UI: avatar + gallery, then upload a new photo from the detail panel.
  await ui.click('#dismiss').catch(() => {});
  await ui.click('#refresh');
  await ui.waitForFunction(() => /entities/.test(document.getElementById('status').textContent));
  await ui.fill('#search', 'Jane Doe'); await ui.dispatchEvent('#search', 'change');
  await ui.waitForSelector('#detail img.photo-lg');
  await ui.waitForFunction(() => document.querySelector('#detail img.photo-lg').naturalWidth > 0);
  ok(true, 'profile photo renders in the detail panel');
  await ui.waitForFunction(() => [...document.querySelectorAll('.gallery img')].filter((i) => i.naturalWidth > 0).length === 2);
  const shown = await ui.$$eval('.gallery img', (els) => els.map((i) => `${i.naturalWidth}x${i.naturalHeight}`).sort());
  ok(JSON.stringify(shown) === JSON.stringify(['160x80', '40x80']), `gallery shows the captured images, not stale ones (${shown})`);
  await ui.waitForTimeout(1500);
  await ui.screenshot({ path: path.join(OUT, '5-graph-photos.png') });
  const before = jane.photo_image_id;
  await ui.setInputFiles('#detail input[type=file]', { name: 'new.png', mimeType: 'image/png',
    buffer: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC', 'base64') });
  await ui.waitForFunction(() => /photo updated|failed/.test(document.getElementById('status').textContent));
  const after = (await api('/api/graph')).nodes.find((n) => n.name === 'Jane Doe').photo_image_id;
  ok(after && after !== before, 'photo replaced from the graph UI');

  ok(errors.length === 0, 'no page errors' + (errors.length ? ': ' + errors.join('; ') : ''));
  console.log('screenshots in', OUT);
  site.close();
  await ctx.close();
})().catch((e) => { console.error('E2E FAILED:', e.message); process.exit(1); });
