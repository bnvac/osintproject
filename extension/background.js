"use strict";
// Context-menu capture. Nothing is collected unless the user clicks a menu item.
const ext = globalThis.browser ?? globalThis.chrome;
const MAX_PAGE_TEXT = 20000;

const MENUS = [
  { id: "tieline-selection", title: "Capture selection to Tieline", contexts: ["selection"] },
  { id: "tieline-page", title: "Capture page to Tieline", contexts: ["page"] },
  { id: "tieline-link", title: "Capture link to Tieline", contexts: ["link"] },
  { id: "tieline-image", title: "Capture image to Tieline", contexts: ["image"] },
  { id: "tieline-shot", title: "Capture page + screenshot to Tieline", contexts: ["page", "selection"] },
  { id: "tieline-scan", title: "Scan page for people (Tieline)", contexts: ["page"] },
  { id: "tieline-research", title: "Research: add this page (Tieline)", contexts: ["page"] },
];

ext.runtime.onInstalled.addListener(async () => {
  await ext.contextMenus.removeAll();
  for (const m of MENUS) ext.contextMenus.create(m);
});

// Structured people/org data the page publishes (schema.org) plus its text. See scan.js.
async function scanTab(tabId) {
  try {
    const [res] = await ext.scripting.executeScript({ target: { tabId }, files: ["scan.js"] });
    return res?.result || { structured: [], text: "" };
  } catch {
    return { structured: [], text: "" };
  }
}

async function pageText(tabId) {
  try {
    const [res] = await ext.scripting.executeScript({
      target: { tabId },
      func: (max) => {
        const meta = document.querySelector('meta[name="description"]')?.content || "";
        const body = (document.body?.innerText || "").replace(/\n{3,}/g, "\n\n");
        return (meta ? meta + "\n\n" : "") + body.slice(0, max);
      },
      args: [MAX_PAGE_TEXT],
    });
    return res?.result || "";
  } catch {
    return ""; // restricted page (browser settings, web store, PDF viewer...)
  }
}

// Where the clicked image sits on screen, plus its alt text. Used to crop a screenshot when the
// image itself cannot be downloaded (cross-origin CDNs without CORS).
async function imageInfo(tabId, frameId, srcUrl) {
  try {
    const [res] = await ext.scripting.executeScript({
      target: { tabId, frameIds: [frameId || 0] },
      func: (src) => {
        const img = [...document.images].find((i) => i.currentSrc === src || i.src === src);
        if (!img) return null;
        const r = img.getBoundingClientRect();
        const fig = img.closest("figure")?.querySelector("figcaption")?.innerText || "";
        return { alt: img.alt || "", caption: fig, rect: { x: r.x, y: r.y, w: r.width, h: r.height },
                 dpr: devicePixelRatio, viewport: { w: innerWidth, h: innerHeight } };
      },
      args: [srcUrl],
    });
    return res?.result || null;
  } catch {
    return null;
  }
}

async function fetchAsDataUrl(url) {
  if (url.startsWith("data:")) return url;
  const r = await fetch(url, { credentials: "omit" });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  const blob = await r.blob();
  if (!blob.type.startsWith("image/")) throw new Error("not an image");
  const buf = new Uint8Array(await blob.arrayBuffer());
  let bin = "";
  for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
  return `data:${blob.type};base64,${btoa(bin)}`;
}

ext.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId === "tieline-research") {
    // A page you opened yourself (LinkedIn included): read it now, then ask who it is about.
    const found = await scanTab(tab.id);
    const researchPage = { url: found.url || info.pageUrl || tab?.url || "", title: found.title || tab?.title || "",
                           text: found.text || "", links: found.links || [], structured: found.structured || [] };
    await ext.storage.session.set({ researchPage });
    await ext.windows.create({ url: ext.runtime.getURL("research.html?page=1"), type: "popup", width: 520, height: 720 });
    return;
  }
  const draft = { url: info.pageUrl || tab?.url || "", title: tab?.title || "", text: "", kind: "page", images: [] };
  switch (info.menuItemId) {
    case "tieline-selection":
      draft.text = info.selectionText || "";
      draft.kind = "selection";
      break;
    case "tieline-page":
      draft.text = await pageText(tab.id);
      break;
    case "tieline-link":
      draft.text = `${info.linkText || ""}\n${info.linkUrl}`.trim();
      draft.kind = "link";
      draft.url = info.linkUrl;
      draft.title = info.linkText || info.linkUrl;
      break;
    case "tieline-scan": {
      const found = await scanTab(tab.id);
      draft.text = found.text;
      draft.scan = found.structured;
      break;
    }
    case "tieline-shot":
      draft.text = info.selectionText || (await pageText(tab.id));
      draft.kind = "screenshot";
      try {
        draft.images.push({ data: await ext.tabs.captureVisibleTab(tab.windowId, { format: "png" }), role: "screenshot" });
      } catch (e) {
        draft.error = "Screenshot failed: " + String(e?.message || e);
      }
      break;
    case "tieline-image": {
      draft.kind = "image";
      const meta = await imageInfo(tab.id, info.frameId, info.srcUrl);
      draft.text = [meta?.alt, meta?.caption].filter(Boolean).join("\n");
      const image = { role: "photo", source_url: info.srcUrl.startsWith("data:") ? "" : info.srcUrl };
      try {
        image.data = await fetchAsDataUrl(info.srcUrl);
      } catch {
        // Fall back to cropping the visible tab around the image (top frame only).
        try {
          if (!meta || (info.frameId || 0) !== 0) throw new Error("image not locatable");
          image.data = await ext.tabs.captureVisibleTab(tab.windowId, { format: "png" });
          image.crop = { ...meta.rect, dpr: meta.dpr };
        } catch (e) {
          draft.error = "Could not read that image: " + String(e?.message || e);
        }
      }
      if (image.data) draft.images.push(image);
      break;
    }
    default:
      return;
  }
  await ext.storage.session.set({ draft });
  await ext.windows.create({ url: ext.runtime.getURL("capture.html?draft=1"), type: "popup", width: 480, height: 720 });
});
