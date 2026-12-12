"use strict";
// Injected into a page only when you scan it, add it to research, or a research run you started
// opens it. Reads the structured data a site already publishes about people and organisations
// (schema.org JSON-LD and microdata), the visible text and the page's links. Nothing is fetched;
// the result goes back to the extension as the script's value.
(() => {
  const MAX_TEXT = 60000, MAX_ITEMS = 100, MAX_LINKS = 400;
  const out = [];
  const str = (v) => (typeof v === "string" ? v : v && typeof v === "object" ? String(v.name || v["@value"] || "") : "")
    .replace(/\s+/g, " ").trim();
  const first = (v) => (Array.isArray(v) ? v[0] : v);
  const urls = (v) => [].concat(v || []).filter((u) => typeof u === "string" && /^https?:\/\//i.test(u)).slice(0, 5);
  const kindOf = (types) => {
    const t = [].concat(types || []).map(String);
    if (t.some((x) => /(^|\/)Person$/.test(x))) return "person";
    if (t.some((x) => /(^|\/)(Organization|Corporation|LocalBusiness|NGO|EducationalOrganization|NewsMediaOrganization)$/.test(x))) return "org";
    return null;
  };
  const push = (item) => { if (item.name && out.length < MAX_ITEMS) out.push(item); };

  const walk = (o, depth) => {
    if (!o || typeof o !== "object" || depth > 8 || out.length >= MAX_ITEMS) return;
    if (Array.isArray(o)) { for (const x of o) walk(x, depth + 1); return; }
    const kind = kindOf(o["@type"]);
    if (kind) {
      push({ type: kind, name: str(o.name), jobTitle: str(first(o.jobTitle)),
             worksFor: kind === "person" ? str(first(o.worksFor || o.affiliation)) : "", sameAs: urls(o.sameAs) });
    }
    for (const [k, v] of Object.entries(o)) if (k !== "@context" && v && typeof v === "object") walk(v, depth + 1);
  };
  for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
    try { walk(JSON.parse(s.textContent), 0); } catch { /* malformed JSON-LD is common; skip it */ }
  }

  // Microdata: only properties that belong to this item, not to an item nested inside it.
  const own = (scope, prop) => [...scope.querySelectorAll(`[itemprop~="${prop}"]`)]
    .filter((e) => e.parentElement?.closest("[itemscope]") === scope || (e.hasAttribute("itemscope") && e.parentElement?.closest("[itemscope]") === scope));
  const value = (e) => (e ? (e.getAttribute("content") || e.getAttribute("href") || e.textContent || "") : "").replace(/\s+/g, " ").trim();
  for (const scope of document.querySelectorAll("[itemscope][itemtype]")) {
    const kind = kindOf((scope.getAttribute("itemtype") || "").split(/\s+/));
    if (!kind) continue;
    const name = value(own(scope, "name").find((e) => !e.hasAttribute("itemscope")));
    const wf = own(scope, "worksFor")[0];
    const wfName = wf ? (wf.hasAttribute("itemscope") ? value(own(wf, "name")[0]) : value(wf)) : "";
    push({ type: kind, name, jobTitle: value(own(scope, "jobTitle")[0]), worksFor: kind === "person" ? wfName : "",
           sameAs: urls(own(scope, "sameAs").map(value)) });
  }

  const meta = document.querySelector('meta[name="description"]')?.content || "";
  const body = (document.body?.innerText || "").replace(/\n{3,}/g, "\n\n");
  const links = [];
  const seen = new Set();
  for (const a of document.querySelectorAll("a[href]")) {
    if (links.length >= MAX_LINKS) break;
    const href = a.href;
    if (!/^https?:/i.test(href) || seen.has(href)) continue;
    seen.add(href);
    links.push({ href, text: (a.innerText || a.getAttribute("aria-label") || a.title || "").replace(/\s+/g, " ").trim().slice(0, 200) });
  }
  const full = (meta ? meta + "\n\n" : "") + body;
  return { structured: out, text: full.slice(0, MAX_TEXT), truncated: full.length > MAX_TEXT, links,
           url: location.href, title: document.title || "" };
})();
