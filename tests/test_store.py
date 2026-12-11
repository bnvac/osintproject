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


PNG = b"\x89PNG\r\n\x1a\nfake"
JPG = b"\xff\xd8\xff\xe0fake"


def img(data=PNG, mime="image/png", role="photo", **kw):
    return dict(data=data, mime=mime, role=role, **kw)


def test_images_saved_to_disk_with_type_extension(store, tmp_path):
    r = cap(store, [{"name": "Jane", "kind": "person"}], images=[img(JPG, "image/jpeg", source_url="https://x/y.jpg")])
    images = store.get_capture(r["id"])["images"]
    assert [(i["mime"], i["role"], i["source_url"]) for i in images] == [("image/jpeg", "photo", "https://x/y.jpg")]
    path, mime = store.image_file(images[0]["id"])
    assert path.parent == tmp_path / "shots" and path.suffix == ".jpg"
    assert path.read_bytes() == JPG and mime == "image/jpeg"


def test_identical_images_share_one_file(store, tmp_path):
    cap(store, [{"name": "A", "kind": "person"}], images=[img()])
    cap(store, [{"name": "B", "kind": "person"}], images=[img()])
    assert len(list((tmp_path / "shots").iterdir())) == 1


def test_image_can_become_entity_photo(store):
    r = cap(store, [{"name": "Jane", "kind": "person"}], images=[img(entity="jane")])
    jane = store.find_entity("Jane")
    image_id = store.get_capture(r["id"])["images"][0]["id"]
    assert store.get_entity(jane)["photo_image_id"] == image_id
    assert next(e for e in store.list_entities() if e["id"] == jane)["photo_image_id"] == image_id


def test_photo_entity_must_be_in_capture(store):
    with pytest.raises(ValueError, match="Bob"):
        cap(store, [{"name": "Jane", "kind": "person"}], images=[img(entity="Bob")])


def test_unknown_image_role_rejected(store):
    with pytest.raises(ValueError, match="role"):
        cap(store, [{"name": "Jane", "kind": "person"}], images=[img(role="selfie")])


def test_entity_lists_images_from_its_sources(store):
    cap(store, [{"name": "Jane", "kind": "person"}], images=[img(), img(JPG, "image/jpeg", role="screenshot")])
    ent = store.get_entity(store.find_entity("Jane"))
    assert sorted(i["role"] for i in ent["images"]) == ["photo", "screenshot"]


def test_migrates_v0_screenshot_column(tmp_path):
    import sqlite3
    shots = tmp_path / "shots"
    shots.mkdir()
    (shots / "old.png").write_bytes(PNG)
    db = sqlite3.connect(tmp_path / "db.sqlite3")
    db.executescript(
        "CREATE TABLE captures (id INTEGER PRIMARY KEY, url TEXT NOT NULL, title TEXT NOT NULL DEFAULT '',"
        " text TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'selection',"
        " tags TEXT NOT NULL DEFAULT '[]', identifiers TEXT NOT NULL DEFAULT '{}', sensitive TEXT NOT NULL DEFAULT '[]',"
        " screenshot TEXT, captured_at TEXT NOT NULL);"
        f"INSERT INTO captures (url, screenshot, captured_at) VALUES ('https://x', '{shots / 'old.png'}', '2026-01-01T00:00:00+00:00');"
    )
    db.commit()
    db.close()
    s = Store(tmp_path / "db.sqlite3", shots)
    images = s.get_capture(1)["images"]
    assert [(i["mime"], i["role"]) for i in images] == [("image/png", "screenshot")]
    assert s.image_file(images[0]["id"])[0].read_bytes() == PNG
    s.close()


def test_forget_removes_entity_and_orphaned_captures(store):
    r1 = cap(store, [{"name": "Jane", "kind": "person"}], images=[img(b"\x89PNG\r\n\x1a\nonly-jane")])
    r2 = cap(store, [{"name": "Jane", "kind": "person"}, {"name": "Bob", "kind": "person"}],
             [{"src": "Jane", "dst": "Bob", "type": "knows"}])
    shot = store.image_file(store.get_capture(r1["id"])["images"][0]["id"])[0]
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


def test_forget_keeps_file_still_used_by_another_capture(store):
    cap(store, [{"name": "Jane", "kind": "person"}], images=[img()])
    r = cap(store, [{"name": "Bob", "kind": "person"}], images=[img()])
    path = store.image_file(store.get_capture(r["id"])["images"][0]["id"])[0]
    store.forget_entity(store.find_entity("Jane"))
    assert path.exists()


def test_merge_keeps_drop_photo_when_keep_has_none(store):
    cap(store, [{"name": "Jane Doe", "kind": "person"}])
    r = cap(store, [{"name": "J. Doe", "kind": "person"}], images=[img(entity="J. Doe")])
    store.merge_entities(store.find_entity("Jane Doe"), store.find_entity("J. Doe"))
    assert store.get_entity(store.find_entity("Jane Doe"))["photo_image_id"] == r["image_ids"][0]


def test_image_ids_are_never_reused(store):
    """Image URLs are cached by browsers, so an id must always mean the same bytes."""
    r1 = cap(store, [{"name": "A", "kind": "person"}], images=[img(b"\x89PNG\r\n\x1a\nfirst")])
    store.delete_captures([r1["id"]])
    r2 = cap(store, [{"name": "B", "kind": "person"}], images=[img(b"\x89PNG\r\n\x1a\nsecond")])
    assert r2["image_ids"][0] != r1["image_ids"][0]
