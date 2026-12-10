from datetime import datetime, timezone

import pytest

from tieline.store import Store
from tieline.vault import export_vault

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "db.sqlite3", tmp_path / "shots")
    s.add_capture(
        url="https://acme.io/team", title="Acme team page", text="Jane Doe leads robotics at Acme Robotics Inc.",
        captured_at=NOW,
        entities=[{"name": "Jane Doe", "kind": "person"}, {"name": "Acme Robotics Inc", "kind": "org"}],
        relations=[{"src": "Jane Doe", "dst": "Acme Robotics Inc", "type": "works_at"}],
    )
    s.add_capture(
        url="https://blog.example/p", title="Private/post", text="personal stuff", captured_at=NOW,
        sensitive=["health"], entities=[{"name": "Jane Doe", "kind": "person"}],
    )
    yield s
    s.close()


def test_writes_entity_notes_with_links_and_sources(store, tmp_path):
    vault = tmp_path / "vault"
    export_vault(store, vault)
    note = (vault / "Tieline" / "People" / "Jane Doe.md").read_text()
    assert "tieline: managed" in note
    assert "[[Tieline/Orgs/Acme Robotics Inc|Acme Robotics Inc]]" in note
    assert "works_at" in note
    assert "https://acme.io/team" in note


def test_sensitive_captures_excluded_by_default(store, tmp_path):
    vault = tmp_path / "vault"
    export_vault(store, vault)
    allnotes = "".join(p.read_text() for p in vault.rglob("*.md"))
    assert "blog.example" not in allnotes


def test_sensitive_captures_included_on_request(store, tmp_path):
    vault = tmp_path / "vault"
    export_vault(store, vault, include_sensitive=True)
    allnotes = "".join(p.read_text() for p in vault.rglob("*.md"))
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
    (people / "Ghost.md").write_text("---\ntieline: managed\n---\nold")
    (people / "My own note.md").write_text("hand written")
    export_vault(store, vault)
    assert not (people / "Ghost.md").exists()
    assert (people / "My own note.md").exists()
