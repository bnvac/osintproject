"use strict";
// Research mode. The server decides what to read next and applies the line; this page only opens
// each URL in a background tab of your browser, reads it with scan.js, closes it and posts what it
// saw. Closing this page or pressing Stop ends the run.
const $ = (id) => document.getElementById(id);
const ORIGINS = ["http://*/*", "https://*/*"];
const pageMode = new URLSearchParams(location.search).has("page");
const state = { run: null, stopped: false, tabId: null, page: null };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const host = (u) => { try { return new URL(u).hostname; } catch { return u; } };
const REASONS = { family: "family", residence: "where someone lives", age: "age", sensitive: "sensitive",
                  off_subject: "not about them", empty: "empty" };

function setMsg(text, isError = false) {
  $("msg").textContent = text;
  $("msg").className = isError ? "error" : "muted";
}

function logLine(text, cls = "") {
  $("progress").hidden = false;
  $("log").prepend(el("li", cls ? { class: cls } : {}, text));
}

function dropped(d) {
  const parts = Object.entries(d || {}).map(([k, n]) => `${n} ${REASONS[k] || k}`);
  return parts.length ? ` · held back: ${parts.join(", ")}` : "";
}

function waitForLoad(tabId, ms) {
  return new Promise((resolve) => {
    let finished = false;
    const done = (ok) => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      ext.tabs.onUpdated.removeListener(onUpdated);
      resolve(ok);
    };
    const onUpdated = (id, info) => { if (id === tabId && info.status === "complete") done(true); };
    const timer = setTimeout(() => done(false), ms);
    ext.tabs.onUpdated.addListener(onUpdated);
    ext.tabs.get(tabId).then((t) => { if (t.status === "complete" && t.url !== "about:blank") done(true); }, () => done(false));
  });
}

async function readInTab(next) {
  let tabId = null;
  try {
    const tab = await ext.tabs.create({ url: next.url, active: false });
    tabId = state.tabId = tab.id;
    await waitForLoad(tabId, next.timeout_ms || 25000);
    await sleep(700); // let client-side pages render
    const [res] = await ext.scripting.executeScript({ target: { tabId }, files: ["scan.js"] });
    const v = res?.result || {};
    return { url: v.url || next.url, title: v.title || "", text: v.text || "", links: v.links || [],
             structured: v.structured || [] };
  } catch {
    return { url: next.url, title: "", text: "", links: [], structured: [] }; // error page or restricted
  } finally {
    if (tabId !== null) ext.tabs.remove(tabId).catch(() => {});
    state.tabId = null;
  }
}

function counts(r) {
  $("counts").textContent = `${r.pages} pages read · ${r.findings} findings for review`;
}

async function loop(next) {
  $("stop").hidden = false;
  $("start").disabled = true;
  while (next && !state.stopped) {
    setMsg(`${next.kind === "search" ? "Searching" : "Reading"} ${host(next.url)}…`);
    await sleep(next.delay_ms || 0);
    if (state.stopped) break;
    const page = await readInTab(next);
    if (state.stopped) break;
    let r;
    try {
      r = await api(`/api/research/${state.run}/page`, { method: "POST", body: page });
    } catch (e) {
      setMsg(e.message, true);
      break;
    }
    counts(r);
    const what = next.kind === "search" ? `search: ${page.links.length} links` : `${host(page.url)}: ${r.added} new`;
    logLine(what + dropped(r.dropped) + (r.error ? ` · ${r.error}` : ""), r.error ? "error" : "");
    next = r.next;
  }
  $("stop").hidden = true;
  $("start").disabled = false;
  if (!state.stopped) setMsg("Done. Review the findings in Tieline's Updates tab.");
  await loadRuns();
}

async function start(grant) {
  let granted = false;
  try { granted = await grant; } catch { granted = false; }
  if (!granted) {
    setMsg("Research needs permission to read the pages it opens. Nothing was started.", true);
    return;
  }
  const seeds = $("seeds").value.split(/\s+/).filter(Boolean);
  try {
    const r = await api("/api/research", { method: "POST", body: {
      subject: $("subject").value.trim(), subject_kind: $("kind").value, context: $("context").value.trim(),
      seed_urls: seeds } });
    state.run = r.id;
    state.stopped = false;
    $("log").replaceChildren();
    logLine(`Run ${r.id} started` + (r.provider === "none" ? " (built-in reader; set research.provider for Claude)" : ""));
    await loop(r.next);
  } catch (e) {
    setMsg(e.message, true);
  }
}

async function stop() {
  state.stopped = true;
  if (state.tabId !== null) ext.tabs.remove(state.tabId).catch(() => {});
  try { await api(`/api/research/${state.run}/stop`, { method: "POST", body: {} }); } catch { /* server gone */ }
  setMsg("Stopped.");
  $("stop").hidden = true;
  $("start").disabled = false;
  await loadRuns();
}

async function addPage() {
  const p = state.page;
  $("addpage").disabled = true;
  setMsg("Reading the page…");
  try {
    const r = await api("/api/research/page", { method: "POST", body: {
      subject: $("subject").value.trim(), subject_kind: $("kind").value, context: $("context").value.trim(),
      url: p.url, title: p.title, text: p.text, links: p.links || [], structured: p.structured || [] } });
    logLine(`${host(p.url)}: ${r.added} new` + dropped(r.dropped) + (r.error ? ` · ${r.error}` : ""), r.error ? "error" : "");
    setMsg(r.added ? "Added. Review the findings in Tieline's Updates tab." : "Nothing new on this page.");
  } catch (e) {
    setMsg(e.message, true);
  } finally {
    $("addpage").disabled = false;
  }
}

async function loadRuns() {
  let runs = [];
  try { runs = (await api("/api/research")).runs; } catch (e) { setMsg(e.message, true); return; }
  $("runs").replaceChildren(...runs.slice(0, 10).map((r) => {
    const li = el("li", {}, `${r.subject} · ${r.status} · ${r.pages} pages · ${r.findings} findings`);
    if (r.status === "running" && r.id !== state.run) {
      li.append(" ", el("button", { class: "small", type: "button", onclick: async () => {
        await api(`/api/research/${r.id}/stop`, { method: "POST", body: {} }).catch(() => {});
        loadRuns();
      } }, "Stop"));
    }
    return li;
  }));
}

async function init() {
  if (pageMode) {
    const { researchPage } = await ext.storage.session.get("researchPage");
    await ext.storage.session.remove("researchPage");
    if (!researchPage) { setMsg("Nothing to add: use the page's right-click menu again.", true); return; }
    state.page = researchPage;
    $("pagemode").hidden = false;
    $("ptitle").textContent = researchPage.title || "(untitled)";
    $("purl").textContent = researchPage.url;
    $("seedlabel").hidden = true;
    $("start").hidden = true;
    $("addpage").hidden = false;
  }
  // Ask for access inside the click itself: browsers only show the prompt during a user gesture.
  $("start").addEventListener("click", () => start(ext.permissions.request({ origins: ORIGINS })));
  $("stop").addEventListener("click", stop);
  $("addpage").addEventListener("click", addPage);
  $("subject").addEventListener("keydown", (e) => { if (e.key === "Enter") (pageMode ? $("addpage") : $("start")).click(); });
  addEventListener("beforeunload", () => { if (state.tabId !== null) ext.tabs.remove(state.tabId); });
  $("subject").focus();
  await loadRuns();
}

init().catch((e) => setMsg(e.message, true));
