from datetime import datetime, timedelta, timezone

import pytest

from tieline.store import Store

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "db.sqlite3", tmp_path / "shots")
    yield s
    s.close()


def cap(store, entities=(), relations=(), **kw):
    args = dict(url="https://example.com/a", title="A", text="text", captured_at=NOW)
    args.update(kw)
    return store.add_capture(entities=list(entities), relations=list(relations), **args)


def test_entities_are_deduplicated_by_normalized_name(store):
    a = cap(store, [{"name": "Jane Doe", "kind": "person"}])
    b = cap(store, [{"name": "  jane   DOE ", "kind": "person"}])
    assert a["entity_ids"]["Jane Doe"] == b["entity_ids"]["  jane   DOE "]
    assert len(store.list_entities()) == 1


def test_same_name_different_kind_is_distinct(store):
    cap(store, [{"name": "Acme", "kind": "org"}, {"name": "Acme", "kind": "topic"}])
    assert len(store.list_entities()) == 2


def test_unknown_kind_rejected(store):
    with pytest.raises(ValueError, match="kind"):
        cap(store, [{"name": "X", "kind": "pet"}])


def test_relation_requires_known_endpoints(store):
    with pytest.raises(ValueError, match="Nobody"):
        cap(store, [{"name": "Jane", "kind": "person"}], [{"src": "Jane", "dst": "Nobody", "type": "knows"}])


def test_relation_can_point_at_existing_entity(store):
    cap(store, [{"name": "Acme Inc", "kind": "org"}])
    cap(store, [{"name": "Jane", "kind": "person"}], [{"src": "Jane", "dst": "acme inc", "type": "works_at"}])
    ent = store.get_entity(store.find_entity("Jane"))
    assert ent["relations"][0]["type"] == "works_at"
    assert ent["relations"][0]["other"] == "Acme Inc"


def test_evidence_includes_co_mentions_and_relations(store):
    r = cap(
        store,
        [{"name": "Jane", "kind": "person"}, {"name": "Bob", "kind": "person"}],
        [{"src": "Jane", "dst": "Bob", "type": "knows"}],
        captured_at=NOW - timedelta(days=10),
    )
    j, b = r["entity_ids"]["Jane"], r["entity_ids"]["Bob"]
    ev = store.evidence(now=NOW)
    assert (j, b, "co_mention", 10) in ev or (b, j, "co_mention", 10) in ev
    assert (j, b, "explicit", 10) in ev


def test_get_entity_lists_sources(store):
    cap(store, [{"name": "Jane", "kind": "person"}], url="https://news.example/x", title="News")
    ent = store.get_entity(store.find_entity("Jane"))
    assert ent["mentions"][0]["url"] == "https://news.example/x"


def test_screenshot_saved_to_disk(store, tmp_path):
    r = cap(store, [{"name": "Jane", "kind": "person"}], screenshot=b"\x89PNGfake")
    path = store.get_capture(r["id"])["screenshot"]
    assert path.startswith(str(tmp_path / "shots"))
    assert open(path, "rb").read() == b"\x89PNGfake"


def test_forget_removes_entity_and_orphaned_captures(store):
    r1 = cap(store, [{"name": "Jane", "kind": "person"}], screenshot=b"png1")
    r2 = cap(store, [{"name": "Jane", "kind": "person"}, {"name": "Bob", "kind": "person"}],
             [{"src": "Jane", "dst": "Bob", "type": "knows"}])
    shot = store.get_capture(r1["id"])["screenshot"]
    jane = store.find_entity("Jane")
    store.forget_entity(jane)
    assert store.find_entity("Jane") is None
    assert store.get_capture(r1["id"]) is None
    assert store.get_capture(r2["id"]) is not None
    import os
    assert not os.path.exists(shot)
    assert store.get_entity(store.find_entity("Bob"))["relations"] == []


def test_merge_moves_mentions_and_keeps_alias(store):
    cap(store, [{"name": "Jane Doe", "kind": "person"}])
    cap(store, [{"name": "J. Doe", "kind": "person"}])
    keep, drop = store.find_entity("Jane Doe"), store.find_entity("J. Doe")
    store.merge_entities(keep, drop)
    assert store.find_entity("J. Doe") == keep
    assert len(store.get_entity(keep)["mentions"]) == 2
    assert "J. Doe" in store.get_entity(keep)["aliases"]


def test_purge_removes_old_captures_and_orphans(store):
    cap(store, [{"name": "Old", "kind": "person"}], captured_at=NOW - timedelta(days=400))
    cap(store, [{"name": "New", "kind": "person"}], captured_at=NOW - timedelta(days=5))
    removed = store.purge(older_than_days=365, now=NOW)
    assert removed == 1
    assert store.find_entity("Old") is None
    assert store.find_entity("New") is not None


def test_sensitive_flags_round_trip(store):
    r = cap(store, [{"name": "Jane", "kind": "person"}], sensitive=["health"])
    assert store.get_capture(r["id"])["sensitive"] == ["health"]
