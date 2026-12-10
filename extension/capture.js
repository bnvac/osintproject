"use strict";
const $ = (id) => document.getElementById(id);
const standalone = new URLSearchParams(location.search).has("draft");
const state = { url: "", title: "", kind: "selection", screenshot: null, tabId: null, windowId: null,
                entities: [], relations: [] };

function setMsg(text, isError = false) {
  $("msg").textContent = text;
  $("msg").className = isError ? "error" : "muted";
}

async function loadDraft() {
  if (standalone) {
    const { draft } = await ext.storage.session.get("draft");
    await ext.storage.session.remove("draft");
    if (!draft) throw new Error("Nothing to capture.");
    Object.assign(state, { url: draft.url, title: draft.title, kind: draft.kind, screenshot: draft.screenshot });
    $("text").value = draft.text || "";
    $("shot").checked = Boolean(draft.screenshot);
    $("shot").disabled = true;
    $("usepage").hidden = true;
    if (draft.screenshotError) setMsg("Screenshot failed: " + draft.screenshotError, true);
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

function renderSource() {
  $("kind").textContent = state.kind;
  $("source").replaceChildren(el("div", { class: "title" }, state.title || "(untitled)"), el("div", { class: "url" }, state.url));
}

function renderEntities() {
  const box = $("entities");
  box.replaceChildren(...state.entities.map((e, i) => el("div", { class: "ent" },
    el("input", { type: "checkbox", checked: e.on, onchange: (ev) => { e.on = ev.target.checked; renderRelationPickers(); } }),
    el("input", { class: "name", value: e.name, onchange: (ev) => { e.name = ev.target.value.trim(); renderRelationPickers(); } }),
    el("select", { onchange: (ev) => { e.kind = ev.target.value; } },
      ...["person", "org", "place", "topic"].map((k) => el("option", { selected: k === e.kind }, k))),
    el("button", { type: "button", class: "small", onclick: () => { state.entities.splice(i, 1); renderEntities(); } }, "×"),
  )));
  if (!state.entities.length) box.append(el("div", { class: "muted" }, "No names found. Add one below."));
  renderRelationPickers();
}

function chosen() { return state.entities.filter((e) => e.on && e.name); }

function renderRelationPickers() {
  const opts = () => chosen().map((e) => el("option", {}, e.name));
  $("rsrc").replaceChildren(...opts());
  $("rdst").replaceChildren(...opts());
  if (chosen().length > 1) $("rdst").selectedIndex = 1;
  state.relations = state.relations.filter((r) => chosen().some((e) => e.name === r.src) && chosen().some((e) => e.name === r.dst));
  $("relations").replaceChildren(...state.relations.map((r, i) => el("div", { class: "rel" },
    `${r.src} → ${r.type} → ${r.dst} `,
    el("button", { type: "button", class: "small", onclick: () => { state.relations.splice(i, 1); renderRelationPickers(); } }, "×"))));
}

async function scan() {
  const text = [state.title, $("text").value, $("note").value].join("\n");
  try {
    const r = await api("/api/extract", { method: "POST", body: { text } });
    const known = new Set(state.entities.map((e) => e.name.toLowerCase()));
    for (const s of r.entities) if (!known.has(s.name.toLowerCase())) state.entities.push({ ...s, on: false });
    renderEntities();
    if (r.sensitive.length) {
      $("warn").hidden = false;
      $("warn").textContent = `Heads up: this touches sensitive categories (${r.sensitive.join(", ")}). ` +
        "Only save it if you have a legitimate reason; it will be flagged and kept out of vault exports.";
    } else {
      $("warn").hidden = true;
    }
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
    let screenshot = state.screenshot;
    if (!standalone && $("shot").checked) {
      screenshot = await ext.tabs.captureVisibleTab(state.windowId, { format: "png" });
    }
    const body = {
      url: state.url, title: state.title, kind: state.kind, text: $("text").value, note: $("note").value,
      tags: $("tags").value.split(",").map((t) => t.trim()).filter(Boolean),
      entities: chosen().map(({ name, kind }) => ({ name, kind })),
      relations: state.relations,
      screenshot: screenshot || undefined,
    };
    const r = await api("/api/captures", { method: "POST", body });
    setMsg(`Saved capture #${r.id} (${Object.keys(r.entity_ids).length} entities).`);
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
  await scan();
})();
