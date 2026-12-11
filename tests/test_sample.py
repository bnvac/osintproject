from tieline.imaging import sniff, strip_metadata
from tieline.sample import SAMPLE_TAG, clear_sample, identicon_png, load_sample, sample_loaded
from tieline.store import Store


def test_identicon_is_a_valid_deterministic_png():
    a = identicon_png("Maya Chen")
    assert sniff(a) == "image/png"
    assert strip_metadata(a, "image/png") == a
    assert identicon_png("Maya Chen") == a
    assert identicon_png("Theo Okafor") != a


def test_load_sample_builds_a_graph_with_photos(tmp_path):
    s = Store(tmp_path / "db", tmp_path / "m")
    n = load_sample(s)
    ents = s.list_entities()
    assert n > 3 and len(ents) >= 8
    people = [e for e in ents if e["kind"] == "person"]
    assert people and all(e["photo_image_id"] for e in people)
    assert all(SAMPLE_TAG in c["tags"] for c in s.list_captures())
    assert all(c["url"].startswith("https://example.") for c in s.list_captures())
    assert sample_loaded(s)
    s.close()


def test_load_sample_is_idempotent(tmp_path):
    s = Store(tmp_path / "db", tmp_path / "m")
    load_sample(s)
    before = len(s.list_captures())
    assert load_sample(s) == 0
    assert len(s.list_captures()) == before
    s.close()


def test_clear_sample_keeps_user_data(tmp_path):
    s = Store(tmp_path / "db", tmp_path / "m")
    load_sample(s)
    s.add_capture(url="https://real.example/me", entities=[{"name": "My Real Contact", "kind": "person"}])
    clear_sample(s)
    assert [e["name"] for e in s.list_entities()] == ["My Real Contact"]
    assert not sample_loaded(s)
    assert list((tmp_path / "m").iterdir()) == []
    s.close()
