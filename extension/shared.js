"use strict";
// Shared helpers for extension pages. Loaded with a plain <script> tag.
const ext = globalThis.browser ?? globalThis.chrome;
const DEFAULTS = { serverUrl: "http://127.0.0.1:8765", token: "" };
const MAX_PAGE_TEXT = 20000;

async function getSettings() {
  return { ...DEFAULTS, ...(await ext.storage.local.get(["serverUrl", "token"])) };
}

async function api(path, { method = "GET", body } = {}) {
  const { serverUrl, token } = await getSettings();
  if (!token) throw new Error("No API token set. Open the extension options and paste the output of `tieline token`.");
  let r;
  try {
    r = await fetch(serverUrl.replace(/\/+$/, "") + path, {
      method,
      headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error(`Cannot reach Tieline at ${serverUrl}. Is \`tieline serve\` running?`);
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}

function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (k === "checked" || k === "selected") n[k] = Boolean(v);
    else n.setAttribute(k, v);
  }
  for (const k of kids) if (k != null) n.append(k instanceof Node ? k : document.createTextNode(String(k)));
  return n;
}
