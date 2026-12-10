"use strict";
// Context-menu capture. Nothing is collected unless the user clicks a menu item.
const ext = globalThis.browser ?? globalThis.chrome;
const MAX_PAGE_TEXT = 20000;

const MENUS = [
  { id: "tieline-selection", title: "Capture selection to Tieline", contexts: ["selection"] },
  { id: "tieline-page", title: "Capture page to Tieline", contexts: ["page"] },
  { id: "tieline-link", title: "Capture link to Tieline", contexts: ["link"] },
  { id: "tieline-shot", title: "Capture page + screenshot to Tieline", contexts: ["page", "selection", "image"] },
];

ext.runtime.onInstalled.addListener(async () => {
  await ext.contextMenus.removeAll();
  for (const m of MENUS) ext.contextMenus.create(m);
});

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

ext.contextMenus.onClicked.addListener(async (info, tab) => {
  const draft = { url: info.pageUrl || tab?.url || "", title: tab?.title || "", text: "", kind: "page", screenshot: null };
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
    case "tieline-shot":
      draft.text = info.selectionText || (await pageText(tab.id));
      draft.kind = "screenshot";
      try {
        draft.screenshot = await ext.tabs.captureVisibleTab(tab.windowId, { format: "png" });
      } catch (e) {
        draft.screenshotError = String(e?.message || e);
      }
      break;
    default:
      return;
  }
  await ext.storage.session.set({ draft });
  await ext.windows.create({ url: ext.runtime.getURL("capture.html?draft=1"), type: "popup", width: 480, height: 720 });
});
