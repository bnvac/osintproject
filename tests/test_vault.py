from datetime import datetime, timezone

import pytest

from tieline.store import Store
from tieline.vault import export_vault

PNG = b"\x89PNG\r\n\x1a\nphoto-bytes"

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "db.sqlite3", tmp_path / "shots")
    s.add_capture(
        url="https://acme.io/team", title="Acme team page", text="Jane Doe leads robotics at Acme Robotics Inc.",
        captured_at=NOW,
        entities=[{"name": "Jane Doe", "kind": "person"}, {"name": "Acme Robotics Inc", "kind": "org"}],
        relations=[{"src": "Jane Doe", "dst": "Acme Robotics Inc", "type": "works_at"}],
        images=[{"data": PNG, "mime": "image/png", "role": "photo", "entity": "Jane Doe"}],
    )
    s.add_capture(
        url="https://blog.example/p", title="Private/post", text="personal stuff", captured_at=NOW,
        sensitive=["health"], entities=[{"name": "Jane Doe", "kind": "person"}],
        images=[{"data": b"\x89PNG\r\n\x1a\nprivate", "mime": "image/png", "role": "photo"}],
    )
    yield s
    s.close()


def test_writes_entity_notes_with_links_and_sources(store, tmp_path):
    vault = tmp_path / "vault"
    export_vault(store, vault)
    note = (vault / "Tieline" / "People" / "Jane Doe.md").read_text(encoding="utf-8")
    assert "tieline: managed" in note
    assert "[[Tieline/Orgs/Acme Robotics Inc|Acme Robotics Inc]]" in note
    assert "works_at" in note
    assert "https://acme.io/team" in note


def test_sensitive_captures_excluded_by_default(store, tmp_path):
    vault = tmp_path / "vault"
    export_vault(store, vault)
    allnotes = "".join(p.read_text(encoding="utf-8") for p in vault.rglob("*.md"))
    assert "blog.example" not in allnotes


def test_sensitive_captures_included_on_request(store, tmp_path):
    vault = tmp_path / "vault"
    export_vault(store, vault, include_sensitive=True)
    allnotes = "".join(p.read_text(encoding="utf-8") for p in vault.rglob("*.md"))
    assert "blog.example" in allnotes


def test_filenames_are_sanitized(store, tmp_path):
    vault = tmp_path / "vault"
    export_vault(store, vault, include_sensitive=True)
    names = [p.name for p in (vault / "Tieline" / "Captures").iterdir()]
    assert any("Private-post" in n for n in names)


def test_stale_managed_notes_removed_but_user_notes_kept(store, tmp_path):
    vault = tmp_path / "vault"
    people = vault / "Tieline" / "People"
    people.mkdir(parents=True)
    (people / "Ghost.md").write_text("---\ntieline: managed\n---\nold", encoding="utf-8")
    (people / "My own note.md").write_text("hand written", encoding="utf-8")
    export_vault(store, vault)
    assert not (people / "Ghost.md").exists()
    assert (people / "My own note.md").exists()


def test_images_copied_and_embedded(store, tmp_path):
    vault = tmp_path / "vault"
    export_vault(store, vault)
    attachments = list((vault / "Tieline" / "Attachments").iterdir())
    assert [a.read_bytes() for a in attachments] == [PNG]
    name = attachments[0].name
    person = (vault / "Tieline" / "People" / "Jane Doe.md").read_text(encoding="utf-8")
    assert f"![[Tieline/Attachments/{name}|160]]" in person
    capture = next((vault / "Tieline" / "Captures").iterdir()).read_text(encoding="utf-8")
    assert f"![[Tieline/Attachments/{name}]]" in capture


def test_sensitive_images_not_exported(store, tmp_path):
    vault = tmp_path / "vault"
    export_vault(store, vault)
    blobs = [a.read_bytes() for a in (vault / "Tieline" / "Attachments").iterdir()]
    assert b"\x89PNG\r\n\x1a\nprivate" not in blobs


def test_stale_attachments_removed_but_user_files_kept(store, tmp_path):
    att = tmp_path / "vault" / "Tieline" / "Attachments"
    att.mkdir(parents=True)
    (att / ("0" * 32 + ".png")).write_bytes(b"old")
    (att / "my diagram.png").write_bytes(b"mine")
    export_vault(store, tmp_path / "vault")
    assert not (att / ("0" * 32 + ".png")).exists()
    assert (att / "my diagram.png").exists()


@pytest.mark.parametrize("raw,expected", [
    ("CON", "_CON"), ("nul.txt", "_nul.txt"), ("Lpt1", "_Lpt1"),
    ("a\x00b\x1fc", "a-b-c"), ("trailing dots...", "trailing dots"), ("Connor", "Connor"),
])
def test_safe_name_is_portable(raw, expected):
    from tieline.vault import safe_name
    assert safe_name(raw) == expected


def test_non_ascii_names_round_trip(tmp_path):
    s = Store(tmp_path / "db.sqlite3", tmp_path / "m")
    s.add_capture(url="https://x", title="Zoë", entities=[{"name": "Zoë Ångström", "kind": "person"}])
    export_vault(s, tmp_path / "v")
    note = tmp_path / "v" / "Tieline" / "People" / "Zoë Ångström.md"
    assert "# Zoë Ångström" in note.read_text(encoding="utf-8")
    s.close()
