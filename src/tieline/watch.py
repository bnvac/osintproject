"""Watchlists: bounded, user-chosen sources checked on a schedule.

A watch is one feed, one page or one company's SEC filings that you (or your agent) added on
purpose. Each check fetches only that target, matches the text against people and organisations
already on your map, and files findings as *updates* for review. Nothing enters the graph until an
update is accepted. There is no open-ended web search and no social-network scraping.

Fetching refuses non-HTTP schemes and private, loopback and link-local addresses (an agent must
not be able to point a watch at your LAN), honours robots.txt for page watches, caps response
size and spaces out requests to the same host.
"""

from __future__ import annotations

import email.utils
import hashlib
import html
import ipaddress
import json
import logging
import re
import socket
import threading
import time
import urllib.error
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import quote_plus, urlsplit

log = logging.getLogger("tieline.watch")
DEFAULT_UA = "Tieline/0.2 (+https://github.com/bnvac/osintproject)"
FIRST_RUN_DAYS = {"rss": 14, "edgar": 30}
MAX_FINDINGS = 10
MAX_SEEN = 500
MAX_LINES = 3000


class FetchError(Exception):
    pass


# ---- network ---------------------------------------------------------------------

def _check_target(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FetchError("only http and https URLs can be watched")
    host = parts.hostname
    try:
        infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise FetchError("host not found") from None
    for info in infos:
        addr = ipaddress.ip_address(info[4][0].split("%")[0])
        if not addr.is_global:
            raise FetchError("refusing a private, loopback or link-local address")
    return host


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_target(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_CheckedRedirects)
_last_hit: dict[str, float] = {}
_robots: dict[str, tuple[float, urllib.robotparser.RobotFileParser | None]] = {}
_net_lock = threading.Lock()


def _polite(host: str, gap: float = 1.0) -> None:
    with _net_lock:
        wait = _last_hit.get(host, 0) + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_hit[host] = time.monotonic()


def _get(url: str, ua: str, timeout: int, max_bytes: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"})
    try:
        with _opener.open(req, timeout=timeout) as r:
            data = r.read(max_bytes + 1)
    except urllib.error.HTTPError as e:
        raise FetchError(f"HTTP {e.code}") from None
    except FetchError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FetchError(f"network error: {getattr(e, 'reason', e)}") from None
    if len(data) > max_bytes:
        raise FetchError("response is larger than watch.max_bytes")
    return data


def _robots_allow(url: str, ua: str, cfg) -> bool:
    parts = urlsplit(url)
    base = f"{parts.scheme}://{parts.netloc}"
    cached = _robots.get(base)
    if cached is None or time.monotonic() - cached[0] > 86400:
        rp = urllib.robotparser.RobotFileParser()
        try:
            rp.parse(_get(base + "/robots.txt", ua, cfg.timeout_seconds, 512_000).decode("utf-8", "replace").splitlines())
        except FetchError as e:
            if str(e).startswith("HTTP 4"):
                rp = None  # RFC 9309: no robots.txt (4xx) means no restrictions
            else:
                raise FetchError("robots.txt unavailable; not fetching") from None
        _robots[base] = cached = (time.monotonic(), rp)
    return cached[1] is None or cached[1].can_fetch(ua, url)


def fetch(url: str, kind: str, cfg) -> bytes:
    host = _check_target(url)
    ua = cfg.user_agent or DEFAULT_UA
    if kind == "page" and cfg.respect_robots and not _robots_allow(url, ua, cfg):
        raise FetchError("blocked by robots.txt")
    _polite(host)
    return _get(url, ua, cfg.timeout_seconds, cfg.max_bytes)


def news_feed_url(query: str) -> str:
    """A Google News RSS search for QUERY, as a suggested feed for a watch."""
    return f"https://news.google.com/rss/search?q={quote_plus(chr(34) + query + chr(34))}&hl=en-US&gl=US&ceid=US:en"


def edgar_url(cik: str) -> str:
    return f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json"


# ---- parsing ---------------------------------------------------------------------

class _Text(HTMLParser):
    BLOCK = {"p", "div", "li", "br", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "td", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "template", "svg"):
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template", "svg") and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._skip:
            return
        if self._in_title:
            self.title += data
        else:
            self.parts.append(data)


def page_text(data: bytes) -> tuple[str, str]:
    p = _Text()
    p.feed(data.decode("utf-8", "replace"))
    p.close()
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.parts))
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    return re.sub(r"\s+", " ", p.title).strip(), text


def _strip_html(s: str) -> str:
    return page_text(f"<div>{s}</div>".encode())[1].replace("\n", " ").strip() if "<" in s else html.unescape(s).strip()


def _date(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    try:
        d = email.utils.parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def parse_feed(data: bytes) -> list[dict]:
    if b"<!ENTITY" in data:
        raise FetchError("feed declares XML entities; refusing to parse")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise FetchError("not a valid RSS or Atom feed") from None
    local = lambda el: el.tag.rsplit("}", 1)[-1]  # noqa: E731

    def child(el, *names):
        for c in el:
            if local(c) in names:
                return c
        return None

    def text(el, *names):
        c = child(el, *names)
        return (c.text or "").strip() if c is not None else ""

    items = []
    if local(root) == "rss" or local(root) == "RDF":
        holder = child(root, "channel") if local(root) == "rss" else root
        for it in (c for c in (holder if holder is not None else []) if local(c) == "item"):
            link = text(it, "link")
            items.append({"id": text(it, "guid") or link or text(it, "title"), "title": _strip_html(text(it, "title")),
                          "link": link, "summary": _strip_html(text(it, "description"))[:1000],
                          "published": _date(text(it, "pubDate", "date"))})
        if local(root) == "RDF":
            items += [{"id": text(it, "link"), "title": _strip_html(text(it, "title")), "link": text(it, "link"),
                       "summary": _strip_html(text(it, "description"))[:1000], "published": _date(text(it, "date"))}
                      for it in root if local(it) == "item"]
    elif local(root) == "feed":
        for it in (c for c in root if local(c) == "entry"):
            links = [c for c in it if local(c) == "link"]
            alt = next((c for c in links if c.get("rel", "alternate") == "alternate"), links[0] if links else None)
            link = alt.get("href", "") if alt is not None else ""
            items.append({"id": text(it, "id") or link, "title": _strip_html(text(it, "title")), "link": link,
                          "summary": _strip_html(text(it, "summary", "content"))[:1000],
                          "published": _date(text(it, "published", "updated"))})
    else:
        raise FetchError("not an RSS or Atom feed")
    return items


def sentences(text: str) -> list[str]:
    out = []
    for chunk in re.split(r"(?<=[.!?])\s+|\n", text):
        s = chunk.strip()
        if 20 <= len(s) <= 400:
            out.append(s)
    return out


def match_entities(text: str, entities: list[dict]) -> list[int]:
    """Ids of people (full names only) and organisations named in TEXT, whole words, any case."""
    names: dict[str, int] = {}
    for e in entities:
        for n in [e["name"], *e.get("aliases", [])]:
            n = n.strip()
            if e["kind"] == "person" and len(n.split()) < 2:
                continue
            if len(n) < 4:
                continue
            names.setdefault(n.casefold(), e["id"])
    if not names or not text:
        return []
    pattern = re.compile(r"(?<!\w)(" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")(?!\w)",
                         re.I)
    return sorted({names[m.group(1).casefold()] for m in pattern.finditer(text)})


def _fp(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


# ---- one check ------------------------------------------------------------------

def check(watch: dict, entities: list[dict], fetch_fn, now: datetime, cfg) -> tuple[dict, list[dict]]:
    """Fetch one watch and return (new_state, findings). Raises FetchError."""
    kind, state, about = watch["kind"], dict(watch.get("state") or {}), watch.get("entity_id")
    findings: list[dict] = []

    def ids_for(text: str) -> list[int]:
        found = set(match_entities(text, entities))
        return sorted(found | {about}) if about else sorted(found)

    if kind == "rss":
        items = parse_feed(fetch_fn(watch["target"], "rss"))
        first = "seen" not in state
        seen = list(state.get("seen", []))
        known = set(seen)
        for it in items:
            if not it["id"] or it["id"] in known:
                continue
            seen.append(it["id"])
            known.add(it["id"])
            if first and it["published"] and now - it["published"] > timedelta(days=FIRST_RUN_DAYS["rss"]):
                continue
            ids = ids_for(f"{it['title']}\n{it['summary']}")
            if ids and len(findings) < MAX_FINDINGS:
                findings.append({"url": it["link"] or watch["target"], "title": it["title"] or "(untitled)",
                                 "summary": it["summary"], "entity_ids": ids,
                                 "fingerprint": _fp("item", it["link"] or it["id"]),
                                 "found_at": it["published"] or now})
        state["seen"] = seen[-MAX_SEEN:]
    elif kind == "page":
        title, text = page_text(fetch_fn(watch["target"], "page"))
        lines = sentences(text)
        hashes = [_fp(line)[:16] for line in lines]
        prev = state.get("lines")
        if prev is not None:
            old = set(prev)
            fresh = [line for line, h in zip(lines, hashes) if h not in old]
            relevant = [line for line in fresh if match_entities(line, entities)] or (fresh if about else [])
            if relevant:
                ids = sorted({i for line in relevant for i in ids_for(line)})
                findings.append({"url": watch["target"], "title": f"Page changed: {title or watch['target']}",
                                 "summary": " … ".join(relevant[:5])[:800], "entity_ids": ids,
                                 "fingerprint": _fp("page", watch["target"], *sorted(_fp(x) for x in relevant)),
                                 "found_at": now})
        state["lines"] = list(dict.fromkeys(hashes))[:MAX_LINES]
    elif kind == "edgar":
        if not cfg.user_agent.strip():
            raise FetchError("SEC requires a contact in the User-Agent: set watch.user_agent, e.g. 'Tieline you@example.com'")
        cik = re.sub(r"\D", "", watch["target"])
        if not cik:
            raise FetchError("an EDGAR watch needs a numeric CIK")
        try:
            doc = json.loads(fetch_fn(edgar_url(cik), "edgar"))
            recent = doc["filings"]["recent"]
            rows = zip(recent["accessionNumber"], recent["form"], recent["filingDate"],
                       recent["primaryDocument"], recent.get("primaryDocDescription") or [""] * len(recent["form"]))
        except (ValueError, KeyError, TypeError):
            raise FetchError("unexpected EDGAR response") from None
        first = "seen" not in state
        seen = list(state.get("seen", []))
        known = set(seen)
        name = str(doc.get("name") or f"CIK {cik}")
        for acc, form, filed, primary, desc in rows:
            if acc in known:
                continue
            seen.append(acc)
            known.add(acc)
            when = _date(filed + "T00:00:00+00:00") or now
            if first and now - when > timedelta(days=FIRST_RUN_DAYS["edgar"]):
                continue
            if len(findings) < MAX_FINDINGS:
                findings.append({
                    "url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{primary}",
                    "title": f"{name} filed {form}" + (f": {desc}" if desc else ""),
                    "summary": f"Form {form} filed {filed}.", "entity_ids": ids_for(name),
                    "fingerprint": _fp("edgar", acc), "found_at": when})
        state["seen"] = seen[-MAX_SEEN:]
    else:
        raise FetchError(f"unknown watch kind {kind!r}")
    return state, findings


# ---- scheduling --------------------------------------------------------------------

def run_due(store, wcfg, fetch_fn, now: datetime, lock=None) -> dict:
    lock = lock or nullcontext()
    with lock:
        due = store.due_watches(now)
        entities = store.entities_for_matching()
    res = {"checked": 0, "new_updates": 0, "errors": 0}
    for w in due:
        res["checked"] += 1
        try:
            state, findings, error = *check(w, entities, fetch_fn, now, wcfg), None
        except FetchError as e:
            state, findings, error = w["state"], [], str(e)[:200]
            res["errors"] += 1
        with lock:
            store.record_watch_check(w["id"], now, state, error)
            for f in findings:
                if store.add_update(w["id"], **f) is not None:
                    res["new_updates"] += 1
    return res


class Watcher:
    """Background scheduler inside `tieline serve`. Only started when watch.enabled is true."""

    def __init__(self, store, cfg, lock):
        self.store, self.cfg, self.lock = store, cfg, lock
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._loop, name="tieline-watch", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._thread.join(timeout=5)

    def _loop(self) -> None:
        self._wake.wait(5)  # let the server come up first
        while not self._stop.is_set():
            self._wake.clear()
            try:
                res = run_due(self.store, self.cfg.watch, lambda url, kind: fetch(url, kind, self.cfg.watch),
                              datetime.now(timezone.utc), self.lock)
                if res["checked"]:
                    log.info("watch run: %d checked, %d new updates, %d errors",
                             res["checked"], res["new_updates"], res["errors"])
            except Exception:
                log.exception("watch run failed")
            self._wake.wait(self.cfg.watch.tick_minutes * 60)
