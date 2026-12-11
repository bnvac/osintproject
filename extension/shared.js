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

// ---- images -----------------------------------------------------------------
// Every image goes through a canvas before upload: that applies EXIF rotation, drops all
// metadata, downsizes huge photos and turns any format the browser can display (AVIF, BMP,
// SVG, HEIC on Safari...) into PNG or JPEG, which the server accepts.
const MAX_IMAGE_DIM = 2048;

function loadImage(src) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("This browser can't read that image format. Save it as JPEG or PNG and try again."));
    img.src = src;
  });
}

async function normalizeImage(source, { crop = null, maxDim = MAX_IMAGE_DIM } = {}) {
  let url = source, revoke = false, type = "";
  if (source instanceof Blob) {
    type = source.type;
    url = URL.createObjectURL(source);
    revoke = true;
  } else {
    type = /^data:([^;,]+)/.exec(source)?.[1] || "";
  }
  try {
    const img = await loadImage(url);
    let sx = 0, sy = 0, sw = img.naturalWidth, sh = img.naturalHeight;
    if (crop) {
      sx = Math.max(0, Math.round(crop.x * crop.dpr));
      sy = Math.max(0, Math.round(crop.y * crop.dpr));
      sw = Math.min(sw - sx, Math.round(crop.w * crop.dpr));
      sh = Math.min(sh - sy, Math.round(crop.h * crop.dpr));
      if (sw < 4 || sh < 4) throw new Error("The image is not visible on screen; scroll to it and try again.");
    }
    if (!sw || !sh) throw new Error("That image is empty.");
    const scale = Math.min(1, maxDim / Math.max(sw, sh));
    const w = Math.max(1, Math.round(sw * scale)), h = Math.max(1, Math.round(sh * scale));
    const canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    const g = canvas.getContext("2d");
    const lossless = /png|gif|svg/.test(type) && w * h <= 1_500_000;
    if (!lossless) { g.fillStyle = "#fff"; g.fillRect(0, 0, w, h); }
    g.drawImage(img, sx, sy, sw, sh, 0, 0, w, h);
    const data = canvas.toDataURL(lossless ? "image/png" : "image/jpeg", 0.88);
    return { data, width: w, height: h };
  } finally {
    if (revoke) URL.revokeObjectURL(url);
  }
}

function imageFilesFrom(dataTransfer) {
  return [...(dataTransfer?.files || [])].filter((f) => f.type.startsWith("image/") || /\.(heic|heif|avif)$/i.test(f.name));
}
