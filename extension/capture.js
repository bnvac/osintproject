"use strict";
const $ = (id) => document.getElementById(id);
const standalone = new URLSearchParams(location.search).has("draft");
const isFirefox = typeof globalThis.browser !== "undefined" && !!globalThis.browser.runtime?.getBrowserInfo;
const MAX_UPLOAD = 14_000_000;
const state = { url: "", title: "", kind: "selection", tabId: null, windowId: null,
                entities: [], relations: [], proposed: [], images: [] };

function setMsg(text, isError = false) {
  $("msg").textContent = text;
  $("msg").className = isError ? "error" : "muted";
}

async function addImage(source, extra = {}) {
  try {
    const norm = await normalizeImage(source, { crop: extra.crop || null });
    state.images.push({ ...norm, role: extra.role || "photo", source_url: extra.source_url || "", entity: extra.entity || "" });
    renderPhotos();
  } catch (e) {
    setMsg(e.message, true);
  }
}

async function addFiles(files) {
  if (!files.length) return;
  setMsg(`Reading ${files.length} image${files.length > 1 ? "s" : ""}…`);
  for (const f of files) await addImage(f, { source_url: "" });
  if (!$("msg").classList.contains("error")) setMsg("");
}

async function loadDraft() {
  if (standalone) {
    const { draft } = await ext.storage.session.get("draft");
    await ext.storage.session.remove("draft");
    if (!draft) throw new Error("Nothing to capture.");
    Object.assign(state, { url: draft.url, title: draft.title, kind: draft.kind });
    $("text").value = draft.text || "";
    $("note").value = draft.note || "";
    $("tags").value = draft.tags || "";
    state.entities = draft.entities || [];
    state.relations = draft.relations || [];
    state.scan = draft.scan || null;
    $("shot").closest("label").hidden = true;
    $("usepage").hidden = true;
    $("scanpage").hidden = true;
    for (const im of draft.images || []) await addImage(im.data, im);
    if (draft.error) setMsg(draft.error, true);
    return;
  }
  const [tab] = await ext.tabs.query({ active: true, currentWindow: true });
  Object.assign(state, { url: tab.url, title: tab.title, tabId: tab.id, windowId: tab.windowId });
  try {
    const [res] = await ext.scripting.executeScript({ target: { tabId: tab.id }, func: () => String(getSelection()) });
    $("text").value = res?.result || "";
  } catch { /* restricted page */ }
  state.kind = $("text").value ? "selection" : "page";
}

// Firefox closes toolbar popups when a file dialog opens, so continue in a window there.
async function popOut() {
  const draft = {
    url: state.url, title: state.title, kind: state.kind, text: $("text").value, note: $("note").value,
    tags: $("tags").value, entities: state.entities, relations: state.relations,
    images: state.images.map(({ data, role, source_url, entity }) => ({ data, role, source_url, entity })),
  };
  await ext.storage.session.set({ draft });
  await ext.windows.create({ url: ext.runtime.getURL("capture.html?draft=1"), type: "popup", width: 480, height: 760 });
  window.close();
}

function renderSource() {
  $("kind").textContent = state.kind;
  $("source").replaceChildren(el("div", { class: "title" }, state.title || "(untitled)"), el("div", { class: "url" }, state.url));
}

function chosen() { return state.entities.filter((e) => e.on && e.name); }

function renderPhotos() {
  const names = chosen().map((e) => e.name);
  for (const im of state.images) if (im.entity && !names.includes(im.entity)) im.entity = "";
  $("photos").replaceChildren(...state.images.map((im, i) => el("div", { class: "photo" },
    el("img", { src: im.data, alt: "", title: `${im.width}×${im.height}` }),
    el("select", { title: "What kind of image", onchange: (ev) => { im.role = ev.target.value; } },
      ...["photo", "screenshot"].map((r) => el("option", { selected: r === im.role }, r))),
    el("select", { title: "Use as profile photo of…", onchange: (ev) => { im.entity = ev.target.value; } },
      el("option", { value: "" }, "not a profile photo"),
      ...names.map((n) => el("option", { value: n, selected: n === im.entity }, "profile: " + n))),
    el("button", { type: "button", class: "small remove", title: "Remove",
      onclick: () => { state.images.splice(i, 1); renderPhotos(); } }, "×"),
  )));
}

function renderEntities() {
  const box = $("entities");
  box.replaceChildren(...state.entities.flatMap((e, i) => [el("div", { class: "ent" },
    el("input", { type: "checkbox", checked: e.on, onchange: (ev) => { e.on = ev.target.checked; renderRelationPickers(); } }),
    el("input", { class: "name", value: e.name, onchange: (ev) => {
      const old = e.name; e.name = ev.target.value.trim();
      for (const p of state.proposed) { if (p.src === old) p.src = e.name; if (p.dst === old) p.dst = e.name; }
      renderRelationPickers();
    } }),
    e.source ? el("span", { class: "src", title: "Published by the page itself as structured data" }, e.source) : null,
    el("select", { onchange: (ev) => { e.kind = ev.target.value; } },
      ...["person", "org", "place", "topic"].map((k) => el("option", { selected: k === e.kind }, k))),
    el("button", { type: "button", class: "small", onclick: () => { state.entities.splice(i, 1); renderEntities(); } }, "×"),
  ), e.hint ? el("div", { class: "hint muted" }, e.hint) : null].filter(Boolean)));
  if (!state.entities.length) box.append(el("div", { class: "muted" }, "No names found. Add one below."));
  renderRelationPickers();
}

function renderRelationPickers() {
  const opts = () => chosen().map((e) => el("option", {}, e.name));
  $("rsrc").replaceChildren(...opts());
  $("rdst").replaceChildren(...opts());
  if (chosen().length > 1) $("rdst").selectedIndex = 1;
  state.relations = state.relations.filter((r) => chosen().some((e) => e.name === r.src) && chosen().some((e) => e.name === r.dst));
  $("relations").replaceChildren(...state.relations.map((r, i) => el("div", { class: "rel" },
    `${r.src} → ${r.type} → ${r.dst} `,
    el("button", { type: "button", class: "small", onclick: () => { state.relations.splice(i, 1); renderRelationPickers(); } }, "×"))));
  renderProposed();
  renderPhotos();
}

// Connections the page's structured data implies (person works for org). Kept apart from
// state.relations so ticking and unticking names never silently drops them.
function renderProposed() {
  const names = new Set(chosen().map((e) => e.name));
  $("proposed").replaceChildren(...state.proposed.map((p) => {
    const ready = names.has(p.src) && names.has(p.dst);
    const box = el("input", { type: "checkbox", checked: p.on && ready, onchange: (ev) => { p.on = ev.target.checked; } });
    box.disabled = !ready;
    return el("label", { class: "inline rel proposed", title: ready ? "" : "Tick both names above to include this" },
      box, `${p.src} → ${p.type} → ${p.dst} `, el("span", { class: "src" }, "from page data"));
  }));
}

function acceptedProposals() {
  const names = new Set(chosen().map((e) => e.name));
  return state.proposed.filter((p) => p.on && names.has(p.src) && names.has(p.dst))
    .filter((p) => !state.relations.some((r) => r.src === p.src && r.dst === p.dst && r.type === p.type))
    .map(({ src, dst, type }) => ({ src, dst, type }));
}

// Ask the server what the scanned page says. Structured items arrive unticked: the user decides.
async function scanPage(structured) {
  const text = [state.title, $("text").value].join("\n");
  const r = await api("/api/scan", { method: "POST", body: { text, structured } });
  const have = new Set(state.entities.map((e) => e.name.toLowerCase()));
  const add = (ent) => {
    if (have.has(ent.name.toLowerCase())) {
      const cur = state.entities.find((e) => e.name.toLowerCase() === ent.name.toLowerCase());
      if (ent.source && !cur.source) Object.assign(cur, { source: ent.source, hint: ent.hint || cur.hint });
      return;
    }
    have.add(ent.name.toLowerCase());
    state.entities.push({ on: false, ...ent });
  };
  for (const s of r.structured) {
    const bits = [s.role, s.org].filter(Boolean).join(" at ");
    add({ name: s.name, kind: s.kind, source: "from page data",
          hint: [bits, s.known_id ? "already on your map" : ""].filter(Boolean).join(" · ") });
    if (s.org) {
      add({ name: s.org, kind: "org", source: "from page data" });
      if (!state.proposed.some((p) => p.src === s.name && p.dst === s.org))
        state.proposed.push({ src: s.name, dst: s.org, type: "works_at", on: true });
    }
  }
  for (const s of r.suggestions) add({ name: s.name, kind: s.kind, hint: s.known_id ? "already on your map" : "" });
  const known = $("known");
  known.hidden = !r.known.length;
  known.replaceChildren(r.known.length ? `Already on your map: ${r.known.map((k) => k.name).join(", ")}` : "");
  showSensitive(r.sensitive);
  renderEntities();
  return r;
}

function showSensitive(list) {
  if (list.length) {
    $("warn").hidden = false;
    $("warn").textContent = `Heads up: this touches sensitive categories (${list.join(", ")}). ` +
      "Only save it if you have a legitimate reason; it will be flagged and kept out of vault exports.";
  } else {
    $("warn").hidden = true;
  }
}

async function scan() {
  const text = [state.title, $("text").value, $("note").value].join("\n");
  try {
    const r = await api("/api/extract", { method: "POST", body: { text } });
    const known = new Set(state.entities.map((e) => e.name.toLowerCase()));
    for (const s of r.entities) if (!known.has(s.name.toLowerCase())) state.entities.push({ ...s, on: false });
    renderEntities();
    showSensitive(r.sensitive);
  } catch (e) {
    setMsg(e.message, true);
  }
}

$("usepage").addEventListener("click", async () => {
  try {
    const [res] = await ext.scripting.executeScript({ target: { tabId: state.tabId },
      func: (max) => (document.body?.innerText || "").slice(0, max), args: [MAX_PAGE_TEXT] });
    $("text").value = res?.result || "";
    state.kind = "page"; renderSource(); scan();
  } catch (e) { setMsg("Cannot read this page: " + e.message, true); }
});
$("scanpage").addEventListener("click", async () => {
  $("scanpage").disabled = true;
  setMsg("Scanning page…");
  try {
    const [res] = await ext.scripting.executeScript({ target: { tabId: state.tabId }, files: ["scan.js"] });
    const found = res?.result || { structured: [], text: "" };
    if (!$("text").value.trim()) { $("text").value = found.text; state.kind = "page"; renderSource(); }
    const r = await scanPage(found.structured);
    setMsg(`Found ${r.structured.length} in page data, ${r.suggestions.length} in text. Tick who to keep.`);
  } catch (e) {
    setMsg("Cannot scan this page: " + e.message, true);
  } finally {
    $("scanpage").disabled = false;
  }
});
$("addphotos").addEventListener("click", () => (isFirefox && !standalone ? popOut() : $("file").click()));
$("file").addEventListener("change", async (ev) => { await addFiles([...ev.target.files]); ev.target.value = ""; });
document.addEventListener("paste", (ev) => {
  const files = imageFilesFrom(ev.clipboardData);
  if (files.length) { ev.preventDefault(); addFiles(files); }
});
document.addEventListener("dragover", (ev) => { ev.preventDefault(); document.body.classList.add("dropping"); });
document.addEventListener("dragleave", (ev) => { if (!ev.relatedTarget) document.body.classList.remove("dropping"); });
document.addEventListener("drop", (ev) => {
  ev.preventDefault();
  document.body.classList.remove("dropping");
  addFiles(imageFilesFrom(ev.dataTransfer));
});
$("rescan").addEventListener("click", scan);
$("addent").addEventListener("click", () => {
  const name = $("newname").value.trim();
  if (!name) return;
  state.entities.push({ name, kind: $("newkind").value, on: true });
  $("newname").value = "";
  renderEntities();
});
$("newname").addEventListener("keydown", (ev) => { if (ev.key === "Enter") $("addent").click(); });
$("addrel").addEventListener("click", () => {
  const src = $("rsrc").value, dst = $("rdst").value, type = $("rtype").value.trim() || "related_to";
  if (!src || !dst || src === dst) return setMsg("Pick two different entities.", true);
  state.relations.push({ src, dst, type });
  renderRelationPickers();
});

$("save").addEventListener("click", async () => {
  $("save").disabled = true;
  setMsg("Saving…");
  try {
    const images = state.images.map(({ data, role, source_url, entity }) => ({ data, role, source_url, entity }));
    if (!standalone && $("shot").checked) {
      const shot = await normalizeImage(await ext.tabs.captureVisibleTab(state.windowId, { format: "png" }));
      images.push({ data: shot.data, role: "screenshot" });
    }
    const size = images.reduce((n, im) => n + im.data.length, 0);
    if (size > MAX_UPLOAD) throw new Error(`Images total ${(size / 1e6).toFixed(1)} MB; remove some (limit ~14 MB per capture).`);
    const body = {
      url: state.url, title: state.title, kind: state.kind, text: $("text").value, note: $("note").value,
      tags: $("tags").value.split(",").map((t) => t.trim()).filter(Boolean),
      entities: chosen().map(({ name, kind }) => ({ name, kind })),
      relations: [...state.relations, ...acceptedProposals()],
      images,
    };
    const r = await api("/api/captures", { method: "POST", body });
    const n = r.image_ids?.length || 0;
    setMsg(`Saved capture #${r.id} (${Object.keys(r.entity_ids).length} entities${n ? `, ${n} image${n > 1 ? "s" : ""}` : ""}).`);
    setTimeout(() => window.close(), 900);
  } catch (e) {
    setMsg(e.message, true);
    $("save").disabled = false;
  }
});

(async () => {
  try {
    await loadDraft();
  } catch (e) {
    setMsg(e.message, true);
  }
  renderSource();
  renderEntities();
  if (state.scan) {
    try {
      const r = await scanPage(state.scan);
      setMsg(`Found ${r.structured.length} in page data, ${r.suggestions.length} in text. Tick who to keep.`);
    } catch (e) { setMsg(e.message, true); }
  } else {
    await scan();
  }
})();

$("research").addEventListener("click", () => {
  ext.tabs.create({ url: ext.runtime.getURL("research.html") });
  if (!standalone) window.close();
});
