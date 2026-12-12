// End-to-end check in headless Chromium against a running `tieline serve` with an empty data dir:
//   onboarding (token, skip, sample data, then you / voice / import), extension options, capture with
//   photos (file picker, a rotated phone JPEG with GPS text in EXIF), right-click image capture
//   (download and crop fallback), page scan of schema.org data, profile photo upload, and the
//   Updates / Watches / Agents tabs plus an outreach draft, then a research run through a fake search
//   engine and town site in background tabs, and "add this page". Fails loudly on any page error.
// Usage: TIELINE_TOKEN=$(tieline token) [TIELINE_URL=http://127.0.0.1:8765] [SITE_PORT=8798] \
//          node scripts/e2e-extension.js [out-dir]
// The server's config needs [research] search_url = "http://127.0.0.1:<SITE_PORT>/search?q={query}".
const { chromium } = require('playwright');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');

const SRC_EXT = path.resolve(__dirname, '..', 'extension');
const OUT = process.argv[2] || fs.mkdtempSync(path.join(os.tmpdir(), 'tieline-e2e-'));
// A copy whose manifest already grants the optional host access, because a headless browser cannot
// click the permission prompt. The prompt path itself is the browser's.
const EXT = path.join(OUT, 'ext');
fs.cpSync(SRC_EXT, EXT, { recursive: true });
{
  const m = JSON.parse(fs.readFileSync(path.join(EXT, 'manifest.json'), 'utf8'));
  m.host_permissions = [...m.host_permissions, ...m.optional_host_permissions];
  fs.writeFileSync(path.join(EXT, 'manifest.json'), JSON.stringify(m, null, 2));
}
const SITE_PORT = Number(process.env.SITE_PORT || 0);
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
  const siteHits = [];
  const html = (res, body) => { res.writeHead(200, { 'Content-Type': 'text/html' }); res.end(body); };
  const site = http.createServer((req, res) => {
    siteHits.push(req.url);
    const sitePort = site.address().port;
    if (req.url.startsWith('/search')) {
      return html(res, `<title>results</title>
        <a href="http://localhost:${sitePort}/officials">Rosa Delgado - Town officials</a>
        <a href="http://localhost:${sitePort}/news/rosa-delgado">Rosa Delgado joins fund board</a>
        <a href="https://www.spokeo.com/Rosa-Delgado">Rosa Delgado address and phone</a>
        <a href="https://www.linkedin.com/in/rosa-delgado">Rosa Delgado | LinkedIn</a>
        <a href="http://127.0.0.1:${sitePort}/search?q=next">Next page</a>`);
    }
    if (req.url === '/officials') {
      return html(res, `<title>Town officials</title>
        <p>Rosa Delgado, Town Administrator of the Town of Millis, presented the budget.</p>
        <p>Mayor Robert Hale thanked Rosa Delgado.</p>
        <p>Rosa Delgado lives at 12 Oak Street with her husband.</p>
        <a href="/login">Log in</a> <a href="/news/rosa-delgado">Rosa Delgado in the news</a>`);
    }
    if (req.url === '/news/rosa-delgado') {
      return html(res, '<title>Fund news</title><p>Rosa Delgado joined the board of directors of the Millis Community Fund.</p>');
    }
    if (req.url === '/photo.jpg') { res.writeHead(200, { 'Content-Type': 'image/jpeg' }); return res.end(plainJpeg); }
    if (req.url === '/team') {
      res.writeHead(200, { 'Content-Type': 'text/html' });
      return res.end(`<title>Kestrel team</title>
        <script type="application/ld+json">{"@context":"https://schema.org","@graph":[
          {"@type":"Person","name":"Dana Whitfield","jobTitle":"CFO","worksFor":{"@type":"Organization","name":"Kestrel Analytics"},
           "sameAs":["https://www.linkedin.com/in/dana-example","javascript:alert(1)"]}]}</script>
        <script type="application/ld+json">{ not json </script>
        <div itemscope itemtype="https://schema.org/Person"><span itemprop="name">Omar Haddad</span>,
          <span itemprop="jobTitle">Head of Sales</span> at
          <span itemprop="worksFor" itemscope itemtype="https://schema.org/Organization"><span itemprop="name">Kestrel Analytics</span></span></div>
        <p>Dana Whitfield and Omar Haddad lead Kestrel Analytics.</p>`);
    }
    res.writeHead(200, { 'Content-Type': 'text/html' });
    res.end('<h1>Team</h1><figure><img src="/photo.jpg" alt="Jane Doe headshot" width="160" height="80"><figcaption>Jane Doe, CTO</figcaption></figure>');
  });
  await new Promise((r) => site.listen(SITE_PORT, '127.0.0.1', r));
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
  await ui.waitForSelector('#ob-setup:not([hidden]) h1');
  ok((await ui.textContent('#ob-setup h1')) === 'Who are you?', 'setup starts with who you are');
  await ui.click('#ob-setup button:has-text("Skip for now")');
  await ui.waitForSelector('#ob-empty:not([hidden])');
  ok(true, 'setup can be skipped');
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

  // 1b. Setup: who you are, your voice from real messages, a contacts import.
  console.log('setup');
  await ui.click('#obsetup');
  await ui.waitForSelector('#ob-setup:not([hidden]) input');
  const [nameIn, mailIn] = await ui.$$('#ob-setup input');
  await nameIn.fill('Alex Morgan'); await mailIn.fill('alex@example.com');
  await ui.click('#ob-setup button:has-text("Next")');
  await ui.waitForSelector('#ob-setup textarea');
  const samples = await ui.$$('#ob-setup textarea');
  await samples[0].fill('hey! you around thurs? i\'m buying coffee');
  await samples[1].fill('ya that works, see u there');
  await ui.click('#ob-setup button:has-text("Read my style")');
  await ui.waitForSelector('#ob-setup .pill.yes');
  const pills = await ui.$$eval('#ob-setup .pill.yes', (e) => e.map((x) => x.textContent));
  ok(pills.includes('all lowercase') && pills.includes('no sign-off'), 'style read from samples: ' + pills.join(', '));
  ok(await ui.$eval('#ob-setup select', (s) => s.value) === 'casual', 'lowercase writer gets casual as everyday tone');
  await ui.waitForFunction(() => [...document.querySelectorAll('#ob-setup .draft')].length >= 3);
  const casualDraft = await ui.$$eval('#ob-setup .draft', (d) => d.map((x) => x.textContent).find((t) => t.startsWith('hey')));
  ok(casualDraft && casualDraft === casualDraft.toLowerCase(), 'casual preview is humanized lowercase: ' + JSON.stringify(casualDraft));
  await ui.screenshot({ path: path.join(OUT, '2b-setup-voice.png'), fullPage: true });
  await ui.click('#ob-setup button:has-text("Save voice")');
  await ui.waitForSelector('#ob-setup input[type=file][accept=".vcf"]', { state: 'attached' });
  await ui.setInputFiles('#ob-setup input[type=file][accept=".vcf"]', { name: 'contacts.vcf', mimeType: 'text/vcard',
    buffer: Buffer.from('BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Riley Park\r\nORG:Kestrel Analytics\r\nUID:riley-1\r\nEND:VCARD\r\n') });
  await ui.waitForFunction(() => /added|error/.test(document.getElementById('ob-setup').textContent));
  ok(/1 added/.test(await ui.textContent('#ob-setup')), 'vCard import from onboarding');
  await ui.screenshot({ path: path.join(OUT, '2c-setup-import.png') });
  await ui.click('#ob-setup button:has-text("Done")');
  await ui.waitForFunction(() => document.getElementById('onboard').hidden);
  const voice = await api('/api/voice');
  ok(voice.default_tone === 'casual' && voice.samples.length === 2, 'voice saved with samples');
  ok((await api('/api/graph')).nodes.some((n) => n.is_you && n.name === 'Alex Morgan'), 'you are on the map');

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

  // 7. Page scan: schema.org JSON-LD and microdata, proposed works_at, nothing ticked by default.
  console.log('scan');
  await tab.goto(siteUrl + '/team');
  const teamTab = await sw.evaluate(async (u) => (await chrome.tabs.query({})).find((t) => t.url === u).id, siteUrl + '/team');
  const scanned = await sw.evaluate((id) => scanTab(id), teamTab);
  const names = scanned.structured.map((x) => `${x.type}:${x.name}:${x.worksFor}`);
  ok(names.includes('person:Dana Whitfield:Kestrel Analytics') && names.includes('person:Omar Haddad:Kestrel Analytics'),
    'JSON-LD and microdata people found with employer: ' + names.join(' | '));
  ok(scanned.structured.find((x) => x.name === 'Dana Whitfield').sameAs.length === 1, 'non-http sameAs links dropped');
  await opt.evaluate((d) => chrome.storage.session.set({ draft: d }),
    { url: siteUrl + '/team', title: 'Kestrel team', kind: 'page', text: scanned.text, scan: scanned.structured, images: [] });
  const sc = await ctx.newPage(); watch(sc, 'scan');
  await sc.setViewportSize({ width: 480, height: 900 });
  await sc.goto(`chrome-extension://${extId}/capture.html?draft=1`);
  await sc.waitForSelector('#entities .src');
  const rows = await sc.$$eval('#entities .ent', (els) => els.map((r) => ({ name: r.querySelector('.name').value,
    on: r.querySelector('input[type=checkbox]').checked, src: !!r.querySelector('.src') })));
  ok(rows.filter((r) => r.src).length >= 3 && rows.every((r) => !r.on), 'scanned names listed, labelled, all unticked');
  for (const row of await sc.$$('#entities .ent')) {
    const n = await row.$eval('.name', (e) => e.value);
    if (n === 'Dana Whitfield' || n === 'Kestrel Analytics') await (await row.$('input[type=checkbox]')).check();
  }
  await sc.waitForSelector('#proposed input:not([disabled])');
  ok(await sc.$eval('#proposed', (p) => /Dana Whitfield → works_at → Kestrel Analytics/.test(p.textContent)), 'works_at proposed from page data');
  await sc.screenshot({ path: path.join(OUT, '6-scan.png'), fullPage: true });
  await sc.click('#save');
  await sc.waitForFunction(() => /Saved|error/i.test(document.getElementById('msg').textContent), null, { timeout: 8000 }).catch(() => {});
  const g2 = await api('/api/graph');
  const id2 = Object.fromEntries(g2.nodes.map((n) => [n.name, n.id]));
  ok(!id2['Omar Haddad'], 'unticked scan result not saved');
  ok(g2.edges.some((e) => [e.source, e.target].includes(id2['Dana Whitfield']) && [e.source, e.target].includes(id2['Kestrel Analytics'])
    && e.types.includes('works_at')), 'Dana works_at Kestrel saved');

  // 8. Tabs and outreach in the graph UI.
  console.log('tabs');
  await ui.click('#refresh');
  await ui.click('#tabs button[data-tab=agents]');
  await ui.waitForSelector('#tab-agents pre.snip');
  ok(/\/mcp/.test(await ui.textContent('#tab-agents')) && /tieline_dossier/.test(await ui.textContent('#tab-agents')), 'agents tab shows MCP endpoint and tools');
  ok(!(await ui.textContent('#tab-agents')).includes(TOKEN), 'token not printed in the agents tab');
  await ui.screenshot({ path: path.join(OUT, '7-agents.png') });
  await ui.click('#tabs button[data-tab=watches]');
  await ui.waitForSelector('#tab-watches .notice');
  await ui.fill('#tab-watches input[placeholder^="https"]', 'https://example.com/feed.xml');
  await ui.click('#tab-watches button:has-text("Add")');
  await ui.waitForFunction(() => /example\.com\/feed\.xml/.test(document.getElementById('tab-watches').textContent));
  ok(true, 'watch added from the UI (watches off: notice shown, nothing fetched)');
  await ui.screenshot({ path: path.join(OUT, '8-watches.png') });
  await ui.click('#tabs button[data-tab=updates]');
  await ui.waitForSelector('#tab-updates p');
  await ui.click('#tabs button[data-tab=map]');
  await ui.fill('#search', 'Dana Whitfield'); await ui.press('#search', 'Enter');
  await ui.waitForSelector('#detail button:has-text("Draft")');
  await ui.click('#detail input[placeholder^="What do you want"]');  // blurs search: must not rebuild the panel
  await ui.waitForTimeout(300);
  await ui.fill('#detail input[placeholder^="What do you want"]', 'Would love your take on our Q3 plan.');
  await ui.click('#detail button:has-text("Draft")');
  await ui.waitForSelector('#detail .draft');
  const drafted = await ui.textContent('#detail .draft');
  ok(drafted.startsWith('Subject: Introduction from Alex Morgan') && /Dear Dana/.test(drafted), 'cold contact gets a formal draft');
  ok(drafted.includes('Q3 plan') && !drafted.includes('20 minutes'), 'your goal replaces the default ask');
  await ui.screenshot({ path: path.join(OUT, '9-outreach.png') });

  // 9. Research mode: a fake search engine and town site, read in background tabs.
  console.log('research');
  const rp = await ctx.newPage(); watch(rp, 'research');
  await rp.goto(`chrome-extension://${extId}/research.html`);
  await rp.fill('#subject', 'Rosa Delgado'); await rp.fill('#context', 'Millis');
  const pagesBefore = ctx.pages().length;
  await rp.click('#start');
  await rp.waitForFunction(() => /^(Done|Stopped)/.test(document.getElementById('msg').textContent)
    || document.getElementById('msg').className === 'error', null, { timeout: 120000 });
  ok(/^Done/.test(await rp.textContent('#msg')), 'research run finished: ' + await rp.textContent('#counts'));
  ok(siteHits.some((u) => u.startsWith('/search')) && siteHits.includes('/officials') && siteHits.includes('/news/rosa-delgado'),
    'searched, then read the result pages in background tabs');
  ok(!siteHits.includes('/login'), 'low-value links skipped');
  await rp.waitForTimeout(500);
  ok(ctx.pages().length === pagesBefore, 'every background tab closed after reading');
  const found = (await api('/api/updates')).updates.filter((u) => u.research_subject === 'Rosa Delgado');
  ok(found.length >= 3, `${found.length} research findings waiting in Updates`);
  ok(!found.some((u) => /Oak Street|husband/.test(u.summary + u.title)), 'home and family never recorded');
  ok(found.some((u) => (u.proposal.relations || []).some((r) => r.type === 'located_in' && r.src === 'Town of Millis')),
    'the town is attached to the employer, not the person');
  await rp.screenshot({ path: path.join(OUT, '10-research.png'), fullPage: true });

  await ui.click('#tabs button[data-tab=updates]');
  await ui.waitForSelector('#tab-updates .item');
  ok((await ui.textContent('#tab-updates')).includes('Research: Rosa Delgado'), 'Updates labels research findings');
  await ui.screenshot({ path: path.join(OUT, '11-research-updates.png'), fullPage: true });
  await ui.locator('#tab-updates .item', { hasText: 'Town Administrator' }).first().locator('button:has-text("Accept")').click();
  await ui.waitForFunction(() => !/Rosa Delgado: Town Administrator/.test(document.getElementById('tab-updates').textContent));
  const g3 = await api('/api/graph');
  const id3 = Object.fromEntries(g3.nodes.map((n) => [n.name, n.id]));
  ok(id3['Rosa Delgado'] && id3['Town of Millis'] && id3['Millis'], 'accepting adds Rosa, her employer and its town');
  ok(g3.edges.some((e) => [e.source, e.target].includes(id3['Rosa Delgado']) && e.types.includes('holds_office')), 'holds_office tie saved');

  // 10. "Research: add this page" on a page you opened yourself.
  await tab.goto(siteUrl + '/officials');
  const offTab = await sw.evaluate(async (u) => (await chrome.tabs.query({})).find((t) => t.url === u).id, siteUrl + '/officials');
  await sw.evaluate(async (id) => {
    const f = await scanTab(id);
    await chrome.storage.session.set({ researchPage: { url: f.url, title: f.title, text: f.text, links: f.links, structured: f.structured } });
  }, offTab);
  const mp = await ctx.newPage(); watch(mp, 'research-page');
  await mp.goto(`chrome-extension://${extId}/research.html?page=1`);
  ok((await mp.textContent('#purl')) === siteUrl + '/officials' && await mp.isHidden('#start'), 'add-this-page shows the page, no browsing');
  await mp.fill('#subject', 'Robert Hale'); await mp.click('#addpage');
  await mp.waitForFunction(() => /Added|Nothing new|error/.test(document.getElementById('msg').textContent + document.getElementById('msg').className));
  ok(/^Added/.test(await mp.textContent('#msg')), 'a page you opened adds findings: ' + await mp.textContent('#log'));

  ok(errors.length === 0, 'no page errors' + (errors.length ? ': ' + errors.join('; ') : ''));
  console.log('screenshots in', OUT);
  site.close();
  await ctx.close();
})().catch((e) => { console.error('E2E FAILED:', e.message); process.exit(1); });
