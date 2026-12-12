from datetime import datetime, timedelta, timezone

import pytest
from test_imports import ICS, LINKEDIN, _mbox

from tieline import service as svc
from tieline.config import load_config
from tieline.service import ApiError
from tieline.store import Store

NOW = datetime(2026, 12, 10, tzinfo=timezone.utc)


@pytest.fixture
def env(tmp_path):
    cfg = load_config(path=tmp_path / "none.toml", env={}, cli={"data_dir": str(tmp_path / "d")})
    s = Store(tmp_path / "d" / "db.sqlite3", tmp_path / "d" / "media")
    yield s, cfg
    s.close()


def seed(s):
    s.set_self("Ben Vaccaro", ["ben@example.com"])
    s.add_capture(url="https://northwind.example/team", title="Northwind team", kind="page",
                  entities=[{"name": "Ben Vaccaro", "kind": "person"}, {"name": "Maya Chen", "kind": "person"},
                            {"name": "Northwind Labs", "kind": "org"}],
                  relations=[{"src": "Ben Vaccaro", "dst": "Maya Chen", "type": "knows"},
                             {"src": "Maya Chen", "dst": "Northwind Labs", "type": "works_at"}])
    s.add_capture(url="https://kestrel.example/about", title="Kestrel founders", kind="page",
                  entities=[{"name": "Maya Chen", "kind": "person"}, {"name": "Theo Okafor", "kind": "person"}],
                  relations=[{"src": "Maya Chen", "dst": "Theo Okafor", "type": "knows"}])


def test_import_requires_you(env):
    s, cfg = env
    with pytest.raises(ApiError) as e:
        svc.run_import(s, cfg, "linkedin", text=LINKEDIN)
    assert e.value.status == 409


def test_linkedin_import_links_you_and_dedupes(env):
    s, cfg = env
    s.set_self("Ben Vaccaro")
    res = svc.run_import(s, cfg, "linkedin", text=LINKEDIN, now=NOW)
    assert (res["added"], res["skipped"]) == (2, 0)
    again = svc.run_import(s, cfg, "linkedin", text=LINKEDIN, now=NOW)
    assert (again["added"], again["skipped"]) == (0, 2)
    maya = svc.dossier(s, cfg, s.find_entity("Maya Chen"))
    assert {t["name"] for t in maya["ties"]} >= {"Ben Vaccaro", "Northwind Labs"}
    assert maya["sources"][0]["date"] == "2024-12-03"


def test_calendar_import_sets_last_contact(env):
    s, cfg = env
    s.set_self("Ben Vaccaro", ["ben@example.com"])
    res = svc.run_import(s, cfg, "ics", text=ICS, now=NOW)
    assert res["added"] == 2 and res["details"]["future"] == 1
    d = svc.dossier(s, cfg, s.find_entity("Maya Chen"))
    assert d["last_contact"] == {"date": "2026-12-01", "kind": "meeting", "title": "Coffee with Maya"}


def test_sensitive_block_policy_applies_to_imports(tmp_path):
    cfg = load_config(path=tmp_path / "none.toml", env={"TIELINE_SENSITIVE_POLICY": "block"},
                      cli={"data_dir": str(tmp_path / "d")})
    s = Store(tmp_path / "db.sqlite3", tmp_path / "m")
    s.set_self("Ben Vaccaro", ["ben@example.com"])
    ics = ICS.replace("Coffee with Maya", "Therapy session")
    res = svc.run_import(s, cfg, "ics", text=ics, now=NOW)
    assert res["blocked"] == 1 and res["added"] == 1
    s.close()


def test_mail_import_replaces_on_reimport(env, tmp_path):
    s, cfg = env
    s.set_self("Ben Vaccaro", ["ben@example.com"])
    path = _mbox(tmp_path, [("Ben <ben@example.com>", "Maya Chen <maya@n.example>", "Mon, 01 Dec 2026 10:00:00 +0000")])
    assert svc.run_import(s, cfg, "mail", path=path, now=NOW)["added"] == 1
    assert svc.run_import(s, cfg, "mail", path=path, now=NOW)["updated"] == 1
    assert len(s.capture_ids_with_tag("mail")) == 1


def test_mail_import_needs_a_file(env):
    s, cfg = env
    s.set_self("Ben")
    with pytest.raises(ApiError, match="mbox"):
        svc.run_import(s, cfg, "mail", text="x")


def test_intro_path_and_search(env):
    s, cfg = env
    seed(s)
    p = svc.intro_path(s, cfg, "Theo Okafor")
    assert [n["name"] for n in p["path"]] == ["Ben Vaccaro", "Maya Chen", "Theo Okafor"]
    assert p["assessment"].startswith("1 introduction away")
    found = svc.search(s, cfg, "chen")
    assert [f["name"] for f in found] == ["Maya Chen"] and found[0]["strength_to_you"] > 0
    assert svc.search(s, cfg, kind="org")[0]["name"] == "Northwind Labs"


def test_draft_outreach_picks_tone_and_uses_graph_facts(env):
    s, cfg = env
    seed(s)
    d = svc.draft_outreach(s, cfg, "Theo Okafor", goal="I'd love your take on field robots.")
    assert d["tone"] == "formal" and "Maya Chen" in d["body"] and "Works with" not in d["body"]
    assert any("Mutual connection: Maya Chen" in f for f in d["facts"])
    s.set_entity_tone(s.find_entity("Theo Okafor"), "casual")
    d2 = svc.draft_outreach(s, cfg, "Theo Okafor")
    assert d2["tone"] == "casual" and d2["body"] == d2["body"].lower()
    with pytest.raises(ApiError):
        svc.draft_outreach(s, cfg, "Theo Okafor", tone="pirate")


def test_voice_round_trip_and_bad_voice(env):
    s, cfg = env
    v = svc.set_voice(s, {"default_tone": "casual", "samples": ["hey! you around?"]})
    assert svc.get_voice(s)["default_tone"] == "casual" and v["samples"] == ["hey! you around?"]
    with pytest.raises(ApiError):
        svc.set_voice(s, {"default_tone": "nope"})


def test_agent_log_is_tagged_and_redacted(env):
    s, cfg = env
    seed(s)
    r = svc.log_interaction(s, cfg, "Hermes Agent", {"person": "Priya Raman", "org": "Harbor & Pine",
                                                     "note": "Intro call. Her card 4111 1111 1111 1111"})
    cap = s.get_capture(r["capture_id"])
    assert cap["kind"] == "agent" and "hermes-agent" in cap["tags"] and cap["url"] == "agent:hermes-agent"
    assert "4111" not in cap["text"]
    assert "Ben Vaccaro" in {e["name"] for e in cap["entities"]}
    with pytest.raises(ApiError):
        svc.log_interaction(s, cfg, "x", {"person": "A B", "when": (NOW + timedelta(days=900)).isoformat()})


def test_agent_dossier_hides_sensitive_sources(env):
    s, cfg = env
    seed(s)
    s.add_capture(url="https://x", title="private", sensitive=["health"],
                  entities=[{"name": "Maya Chen", "kind": "person"}])
    eid = s.find_entity("Maya Chen")
    assert svc.dossier(s, cfg, eid, for_agent=True)["hidden_sensitive_sources"] == 1
    assert svc.dossier(s, cfg, eid)["hidden_sensitive_sources"] == 0


def test_accepting_an_update_creates_a_sourced_capture(env):
    s, cfg = env
    seed(s)
    wid = s.add_watch(kind="rss", target="https://news.example/f", label="", entity_id=None, interval_hours=24)
    uid = s.add_update(wid, url="https://news.example/a", title="Maya Chen joins board", summary="Big news",
                       entity_ids=[s.find_entity("Maya Chen")], fingerprint="f", found_at=NOW)
    r = svc.review_update(s, cfg, uid, "accept")
    cap = s.get_capture(r["capture_id"])
    assert cap["kind"] == "watch" and cap["url"] == "https://news.example/a"
    assert s.get_update(uid)["status"] == "accepted"
    assert svc.review_update(s, cfg, uid, "accept")["capture_id"] == r["capture_id"]


def test_add_watch_validation(env):
    s, cfg = env
    seed(s)
    with pytest.raises(ApiError, match="kind"):
        svc.add_watch(s, cfg, {"kind": "twitter", "target": "x"})
    with pytest.raises(ApiError, match="CIK"):
        svc.add_watch(s, cfg, {"kind": "edgar", "target": "Kestrel"})
    with pytest.raises(ApiError, match="interval"):
        svc.add_watch(s, cfg, {"kind": "rss", "target": "https://x.example/f", "interval_hours": 1})
    r = svc.add_watch(s, cfg, {"kind": "rss", "target": "https://x.example/f", "about": "Maya Chen"})
    assert r["enabled_globally"] is False
    assert s.get_watch(r["id"])["entity_id"] == s.find_entity("Maya Chen")


def test_scan_page_marks_known_people(env):
    s, cfg = env
    seed(s)
    r = svc.scan_page(s, {"text": "Maya Chen spoke with Ava Lindqvist of Brightline Capital LLC.",
                          "structured": [{"type": "person", "name": "Ava Lindqvist", "jobTitle": "Partner",
                                          "worksFor": "Brightline Capital", "sameAs": ["https://x.example/ava", "js:x"]},
                                         {"type": "event", "name": "x"}]})
    assert r["structured"] == [{"name": "Ava Lindqvist", "kind": "person", "role": "Partner",
                                "org": "Brightline Capital", "links": ["https://x.example/ava"], "known_id": None}]
    assert [k["name"] for k in r["known"]] == ["Maya Chen"]
    assert all(x["name"] != "Ava Lindqvist" for x in r["suggestions"])


def test_voice_preview_shows_each_tone_humanized(env):
    s, cfg = env
    voice = svc.get_voice(s)
    voice["tones"]["casual"]["body"] = "Hey {first_name}! I am around next week. {ask}"
    out = svc.preview_voice({"voice": voice, "goal": "Want to grab coffee?"})
    assert set(out["previews"]) == set(voice["tones"])
    casual = out["previews"]["casual"]["body"]
    assert casual == casual.lower() and "i'm around" in casual and not casual.endswith(".")
    assert out["previews"]["formal"]["body"].startswith("Dear ")
    assert out["sample"]["name"]  # the made-up recipient is shown so nobody mistakes it for real data
    with pytest.raises(ApiError):
        svc.preview_voice({"voice": {"tones": {"casual": {"body": ""}}}})


def test_linkedin_messages_and_invitations_import(env):
    from test_imports import LI_INVITES, LI_MESSAGES
    s, cfg = env
    s.set_self("Ben Vaccaro", [])
    res = svc.run_import(s, cfg, "linkedin_messages", text=LI_MESSAGES, now=NOW)
    assert res["added"] == 3
    again = svc.run_import(s, cfg, "linkedin_messages", text=LI_MESSAGES, now=NOW)
    assert again["updated"] == 3 and again["added"] == 0  # counts refresh in place
    res = svc.run_import(s, cfg, "linkedin_invitations", text=LI_INVITES, now=NOW)
    assert res["added"] == 2
    maya = s.get_entity(s.find_entity("Maya Chen"))
    assert any(r["type"] == "messages" for r in maya["relations"])
