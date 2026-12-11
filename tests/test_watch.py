import json
from datetime import datetime, timedelta, timezone

import pytest

from tieline.config import WatchConfig
from tieline.store import Store
from tieline.watch import FetchError, check, fetch, match_entities, page_text, parse_feed, run_due

NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
ENTS = [{"id": 1, "name": "Maya Chen", "kind": "person", "aliases": []},
        {"id": 2, "name": "Kestrel Robotics", "kind": "org", "aliases": ["Kestrel"]},
        {"id": 3, "name": "Theo", "kind": "person", "aliases": []}]

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>News</title>
<item><guid>a</guid><title>Kestrel Robotics raises Series B</title><link>https://news.example/a</link>
<description>&lt;p&gt;Led by Harbor &amp;amp; Pine.&lt;/p&gt;</description><pubDate>Tue, 08 Dec 2026 09:00:00 GMT</pubDate></item>
<item><guid>b</guid><title>Old news about Maya Chen</title><link>https://news.example/b</link>
<pubDate>Mon, 02 Mar 2026 09:00:00 GMT</pubDate></item>
<item><guid>c</guid><title>Weather today</title><link>https://news.example/c</link>
<pubDate>Wed, 09 Dec 2026 09:00:00 GMT</pubDate></item>
</channel></rss>""".encode()

ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom"><title>Blog</title>
<entry><id>tag:x,1</id><title>Maya Chen joins the board</title><link href="https://blog.example/1"/>
<updated>2026-12-09T10:00:00Z</updated><summary>Big news.</summary></entry></feed>"""


def watch(kind="rss", target="https://news.example/feed", entity_id=None, state=None, wid=7):
    return {"id": wid, "kind": kind, "target": target, "entity_id": entity_id, "state": state or {}}


def fake(payloads):
    calls = []

    def f(url, kind):
        calls.append((url, kind))
        p = payloads[url] if isinstance(payloads, dict) else payloads
        if isinstance(p, Exception):
            raise p
        return p
    f.calls = calls
    return f


def test_parse_rss_and_atom():
    items = parse_feed(RSS)
    assert [i["id"] for i in items] == ["a", "b", "c"]
    assert items[0]["summary"] == "Led by Harbor & Pine." and items[0]["published"].day == 8
    [entry] = parse_feed(ATOM)
    assert entry["link"] == "https://blog.example/1" and entry["title"] == "Maya Chen joins the board"


def test_parse_feed_rejects_garbage():
    with pytest.raises(FetchError, match="feed"):
        parse_feed(b"<html><body>nope</body></html>")


def test_page_text_drops_scripts():
    title, text = page_text(b"<html><title>Team</title><script>var Maya='x'</script><p>Maya Chen leads.</p></html>")
    assert title == "Team" and "Maya Chen leads." in text and "var" not in text


def test_match_entities_needs_full_person_names_and_word_boundaries():
    assert match_entities("Maya Chen met the Kestrel team", ENTS) == [1, 2]
    assert match_entities("Mayan Chenille and Theo", ENTS) == []
    assert match_entities("KESTREL ROBOTICS news", ENTS) == [2]


def test_rss_first_run_keeps_recent_matches_only():
    state, found = check(watch(), ENTS, fake(RSS), NOW, WatchConfig())
    assert [f["title"] for f in found] == ["Kestrel Robotics raises Series B"]
    assert found[0]["entity_ids"] == [2] and found[0]["url"] == "https://news.example/a"
    assert set(state["seen"]) == {"a", "b", "c"}
    again_state, again = check(watch(state=state), ENTS, fake(RSS), NOW, WatchConfig())
    assert again == []


def test_rss_watch_about_an_entity_keeps_unmatched_recent_items():
    _, found = check(watch(entity_id=1), ENTS, fake(RSS), NOW, WatchConfig())
    assert [f["title"] for f in found] == ["Kestrel Robotics raises Series B", "Weather today"]
    assert all(1 in f["entity_ids"] for f in found)


def test_page_watch_baselines_then_reports_new_lines_about_people():
    v1 = b"<html><title>Team</title><p>Our team builds field robots for farms.</p></html>"
    v2 = (b"<html><title>Team</title><p>Our team builds field robots for farms.</p>"
          b"<p>Maya Chen joins as VP of Partnerships this month.</p><p>We moved offices across town.</p></html>")
    state, found = check(watch("page", "https://kestrel.example/team"), ENTS, fake(v1), NOW, WatchConfig())
    assert found == [] and state["lines"]
    state2, found = check(watch("page", "https://kestrel.example/team", state=state), ENTS, fake(v2), NOW, WatchConfig())
    assert len(found) == 1 and found[0]["entity_ids"] == [1]
    assert "Maya Chen joins" in found[0]["summary"] and "offices" not in found[0]["summary"]
    _, again = check(watch("page", "https://kestrel.example/team", state=state2), ENTS, fake(v2), NOW, WatchConfig())
    assert again == []


EDGAR = json.dumps({"name": "KESTREL ROBOTICS INC", "filings": {"recent": {
    "accessionNumber": ["0001-26-000002", "0001-25-000001"], "form": ["D", "10-K"],
    "filingDate": ["2026-12-01", "2025-03-01"], "primaryDocument": ["primary_doc.xml", "k.htm"],
    "primaryDocDescription": ["Notice of exempt offering", "Annual report"]}}}).encode()


def test_edgar_needs_contact_user_agent():
    with pytest.raises(FetchError, match="user_agent"):
        check(watch("edgar", "320193"), ENTS, fake(EDGAR), NOW, WatchConfig())


def test_edgar_reports_recent_filings():
    cfg = WatchConfig(user_agent="Tieline me@example.com")
    f = fake({"https://data.sec.gov/submissions/CIK0000320193.json": EDGAR})
    state, found = check(watch("edgar", "320193", entity_id=2), ENTS, f, NOW, cfg)
    assert [x["title"] for x in found] == ["KESTREL ROBOTICS INC filed D: Notice of exempt offering"]
    assert found[0]["url"] == "https://www.sec.gov/Archives/edgar/data/320193/000126000002/primary_doc.xml"
    assert found[0]["entity_ids"] == [2]
    assert set(state["seen"]) == {"0001-26-000002", "0001-25-000001"}


def test_run_due_records_updates_and_errors(tmp_path):
    s = Store(tmp_path / "db.sqlite3", tmp_path / "m")
    s.add_capture(url="x", entities=[{"name": "Kestrel Robotics", "kind": "org"}])
    ok = s.add_watch(kind="rss", target="https://news.example/feed", label="", entity_id=None, interval_hours=24)
    bad = s.add_watch(kind="rss", target="https://down.example/feed", label="", entity_id=None, interval_hours=24)
    f = fake({"https://news.example/feed": RSS, "https://down.example/feed": FetchError("HTTP 503")})
    res = run_due(s, WatchConfig(enabled=True), f, NOW)
    assert res == {"checked": 2, "new_updates": 1, "errors": 1}
    assert s.get_watch(bad)["last_error"] == "HTTP 503" and s.get_watch(ok)["last_error"] is None
    [u] = s.list_updates("pending")
    assert u["title"] == "Kestrel Robotics raises Series B" and u["watch_id"] == ok
    assert run_due(s, WatchConfig(enabled=True), f, NOW + timedelta(hours=1))["checked"] == 0
    s.close()


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/x", "http://127.0.0.1:8765/api/graph",
                                 "http://localhost/x", "http://10.0.0.5/x", "http://[::1]/x"])
def test_fetch_refuses_local_and_odd_targets(url):
    with pytest.raises(FetchError):
        fetch(url, "page", WatchConfig())
