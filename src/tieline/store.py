"""SQLite-backed store for captures, entities, mentions and relations.

Every mention and relation points back at the capture (URL + time) it came
from, so any fact in the graph can be traced to its source.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

KINDS = ("person", "org", "place", "topic")
IMAGE_ROLES = ("photo", "screenshot")
IMAGE_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}
SCHEMA_VERSION = 1

_SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS captures (
    id INTEGER PRIMARY KEY,
    url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'selection',
    tags TEXT NOT NULL DEFAULT '[]',
    identifiers TEXT NOT NULL DEFAULT '{}',
    sensitive TEXT NOT NULL DEFAULT '[]',
    screenshot TEXT,  -- v0 only; migrated into images
    captured_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    photo_image_id INTEGER REFERENCES images(id) ON DELETE SET NULL,
    UNIQUE (kind, key)
);
CREATE TABLE IF NOT EXISTS images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,  -- ids are URLs that browsers cache: never reuse one
    capture_id INTEGER NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
    sha TEXT NOT NULL,
    mime TEXT NOT NULL,
    role TEXT NOT NULL,
    source_url TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS aliases (
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    alias TEXT NOT NULL,
    key TEXT NOT NULL,
    PRIMARY KEY (entity_id, key)
);
CREATE TABLE IF NOT EXISTS mentions (
    capture_id INTEGER NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
    entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    PRIMARY KEY (capture_id, entity_id)
);
CREATE TABLE IF NOT EXISTS relations (
    id INTEGER PRIMARY KEY,
    src INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    dst INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
    type TEXT NOT NULL,
    capture_id INTEGER REFERENCES captures(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS mentions_entity ON mentions(entity_id);
CREATE INDEX IF NOT EXISTS relations_src ON relations(src);
CREATE INDEX IF NOT EXISTS relations_dst ON relations(dst);
CREATE INDEX IF NOT EXISTS images_capture ON images(capture_id);
CREATE INDEX IF NOT EXISTS images_sha ON images(sha);
"""


def normalize(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", name.casefold())).strip()


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Store:
    def __init__(self, db_path: Path, media_dir: Path):
        self.db_path = Path(db_path)
        self.media_dir = Path(media_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self._migrate()

    def _migrate(self) -> None:
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version >= SCHEMA_VERSION:
            self.db.execute("PRAGMA foreign_keys = ON")
            return
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(entities)")}
        if cols and "photo_image_id" not in cols:
            self.db.execute("ALTER TABLE entities ADD COLUMN photo_image_id INTEGER REFERENCES images(id) ON DELETE SET NULL")
        self.db.executescript(_SCHEMA)
        with self.db:
            for row in self.db.execute("SELECT id, screenshot, captured_at FROM captures WHERE screenshot IS NOT NULL").fetchall():
                legacy = Path(row["screenshot"])
                if legacy.exists():
                    sha = self._write_media(legacy.read_bytes(), "image/png")
                    self.db.execute(
                        "INSERT INTO images (capture_id, sha, mime, role, source_url, created_at) VALUES (?,?,?,?,?,?)",
                        (row["id"], sha, "image/png", "screenshot", None, row["captured_at"]))
                    if legacy != self._media_path(sha, "image/png"):
                        legacy.unlink()
                self.db.execute("UPDATE captures SET screenshot=NULL WHERE id=?", (row["id"],))
            self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def close(self) -> None:
        self.db.close()

    # ---- writes -----------------------------------------------------------

    def add_capture(
        self,
        *,
        url: str,
        title: str = "",
        text: str = "",
        note: str = "",
        kind: str = "selection",
        tags: Iterable[str] = (),
        identifiers: dict | None = None,
        sensitive: Iterable[str] = (),
        images: list[dict] = (),
        entities: list[dict] = (),
        relations: list[dict] = (),
        captured_at: datetime | None = None,
    ) -> dict[str, Any]:
        for e in entities:
            if e.get("kind") not in KINDS:
                raise ValueError(f"entity {e.get('name')!r}: kind must be one of {', '.join(KINDS)}")
            if not normalize(e.get("name", "")):
                raise ValueError("entity name must not be empty")
        for im in images:
            if im.get("role", "photo") not in IMAGE_ROLES:
                raise ValueError(f"image role must be one of {', '.join(IMAGE_ROLES)}")
            if im.get("mime") not in IMAGE_EXT:
                raise ValueError(f"image type must be one of {', '.join(IMAGE_EXT)}")
        when = _iso(captured_at or _now())
        written: list[Path] = []
        try:
            with self.db:
                cur = self.db.execute(
                    "INSERT INTO captures (url, title, text, note, kind, tags, identifiers, sensitive, captured_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (url, title, text, note, kind, json.dumps(list(tags)), json.dumps(identifiers or {}),
                     json.dumps(sorted(set(sensitive))), when),
                )
                cap_id = cur.lastrowid
                ids: dict[str, int] = {}
                local: dict[str, int] = {}
                for e in entities:
                    eid = self._upsert_entity(e["name"].strip(), e["kind"], when)
                    ids[e["name"]] = eid
                    local[normalize(e["name"])] = eid
                    self.db.execute("INSERT OR IGNORE INTO mentions VALUES (?,?)", (cap_id, eid))
                for r in relations:
                    src = self._resolve(r.get("src", ""), local)
                    dst = self._resolve(r.get("dst", ""), local)
                    rtype = (r.get("type") or "related_to").strip()
                    self.db.execute(
                        "INSERT INTO relations (src, dst, type, capture_id, created_at) VALUES (?,?,?,?,?)",
                        (src, dst, rtype, cap_id, when),
                    )
                image_ids = []
                for im in images:
                    target = None
                    if im.get("entity"):
                        target = local.get(normalize(im["entity"]))
                        if target is None:
                            raise ValueError(f"photo subject {im['entity']!r} is not an entity in this capture")
                    existed = self._media_path(hashlib.sha256(im["data"]).hexdigest()[:32], im["mime"]).exists()
                    sha = self._write_media(im["data"], im["mime"])
                    if not existed:
                        written.append(self._media_path(sha, im["mime"]))
                    iid = self.db.execute(
                        "INSERT INTO images (capture_id, sha, mime, role, source_url, created_at) VALUES (?,?,?,?,?,?)",
                        (cap_id, sha, im["mime"], im.get("role", "photo"), im.get("source_url"), when),
                    ).lastrowid
                    image_ids.append(iid)
                    if target is not None:
                        self.db.execute("UPDATE entities SET photo_image_id=? WHERE id=?", (iid, target))
        except Exception:
            for path in written:
                path.unlink(missing_ok=True)
            raise
        return {"id": cap_id, "entity_ids": ids, "image_ids": image_ids}

    def _resolve(self, name: str, local: dict[str, int]) -> int:
        key = normalize(name)
        if key in local:
            return local[key]
        found = self.find_entity(name)
        if found is None:
            raise ValueError(f"relation endpoint {name!r} is not an entity in this capture or the graph")
        return found

    def _upsert_entity(self, name: str, kind: str, when: str) -> int:
        key = normalize(name)
        row = self.db.execute("SELECT id FROM entities WHERE kind=? AND key=?", (kind, key)).fetchone()
        if row:
            return row["id"]
        row = self.db.execute(
            "SELECT e.id FROM aliases a JOIN entities e ON e.id=a.entity_id WHERE a.key=? AND e.kind=?", (key, kind)
        ).fetchone()
        if row:
            return row["id"]
        return self.db.execute(
            "INSERT INTO entities (kind, name, key, created_at) VALUES (?,?,?,?)", (kind, name, key, when)
        ).lastrowid

    def _media_path(self, sha: str, mime: str) -> Path:
        return self.media_dir / f"{sha}.{IMAGE_EXT[mime]}"

    def _write_media(self, data: bytes, mime: str) -> str:
        sha = hashlib.sha256(data).hexdigest()[:32]
        path = self._media_path(sha, mime)
        if not path.exists():
            self.media_dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(path)
        return sha

    def image_file(self, image_id: int) -> tuple[Path, str] | None:
        row = self.db.execute("SELECT sha, mime FROM images WHERE id=?", (image_id,)).fetchone()
        return (self._media_path(row["sha"], row["mime"]), row["mime"]) if row else None

    def set_entity_photo(self, entity_id: int, image_id: int | None) -> None:
        with self.db:
            self.db.execute("UPDATE entities SET photo_image_id=? WHERE id=?", (image_id, entity_id))

    def forget_entity(self, entity_id: int) -> dict[str, int]:
        """Remove an entity, its links, and any capture left about nobody."""
        with self.db:
            caps = [r["capture_id"] for r in self.db.execute(
                "SELECT capture_id FROM mentions WHERE entity_id=?", (entity_id,))]
            self.db.execute("DELETE FROM entities WHERE id=?", (entity_id,))
            orphans = [c for c in caps if not self.db.execute(
                "SELECT 1 FROM mentions WHERE capture_id=?", (c,)).fetchone()]
            removed = self._delete_captures(orphans)
        return {"captures_removed": removed}

    def merge_entities(self, keep_id: int, drop_id: int) -> None:
        if keep_id == drop_id:
            return
        with self.db:
            drop = self.db.execute("SELECT name, key FROM entities WHERE id=?", (drop_id,)).fetchone()
            if drop is None or not self.db.execute("SELECT 1 FROM entities WHERE id=?", (keep_id,)).fetchone():
                raise ValueError("both entities must exist")
            self.db.execute(
                "UPDATE entities SET photo_image_id = COALESCE(photo_image_id,"
                " (SELECT photo_image_id FROM entities WHERE id=?)) WHERE id=?", (drop_id, keep_id))
            self.db.execute("UPDATE OR IGNORE mentions SET entity_id=? WHERE entity_id=?", (keep_id, drop_id))
            self.db.execute("UPDATE relations SET src=? WHERE src=?", (keep_id, drop_id))
            self.db.execute("UPDATE relations SET dst=? WHERE dst=?", (keep_id, drop_id))
            self.db.execute("UPDATE OR IGNORE aliases SET entity_id=? WHERE entity_id=?", (keep_id, drop_id))
            self.db.execute("INSERT OR IGNORE INTO aliases VALUES (?,?,?)", (keep_id, drop["name"], drop["key"]))
            self.db.execute("DELETE FROM relations WHERE src=dst")
            self.db.execute("DELETE FROM entities WHERE id=?", (drop_id,))

    def capture_ids_with_tag(self, tag: str) -> list[int]:
        return [r["id"] for r in self.db.execute(
            "SELECT c.id FROM captures c, json_each(c.tags) t WHERE t.value = ?", (tag,))]

    def delete_captures(self, ids: list[int]) -> int:
        """Delete captures (and their images), then any entity left with no evidence."""
        with self.db:
            removed = self._delete_captures(ids)
            self._delete_orphan_entities()
        return removed

    def _delete_orphan_entities(self) -> None:
        self.db.execute(
            "DELETE FROM entities WHERE id NOT IN (SELECT entity_id FROM mentions)"
            " AND id NOT IN (SELECT src FROM relations) AND id NOT IN (SELECT dst FROM relations)"
        )

    def purge(self, older_than_days: int, now: datetime | None = None) -> int:
        """Retention: drop captures older than N days, then entities with no evidence left."""
        now = now or _now()
        cutoff = _iso(now - timedelta(days=older_than_days))
        with self.db:
            ids = [r["id"] for r in self.db.execute("SELECT id FROM captures WHERE captured_at < ?", (cutoff,))]
            removed = self._delete_captures(ids)
            self._delete_orphan_entities()
        return removed

    def _delete_captures(self, ids: list[int]) -> int:
        files: set[tuple[str, str]] = set()
        for cid in ids:
            files.update((r["sha"], r["mime"]) for r in self.db.execute(
                "SELECT sha, mime FROM images WHERE capture_id=?", (cid,)))
            self.db.execute("DELETE FROM captures WHERE id=?", (cid,))
        for sha, mime in files:
            if not self.db.execute("SELECT 1 FROM images WHERE sha=? AND mime=?", (sha, mime)).fetchone():
                self._media_path(sha, mime).unlink(missing_ok=True)
        return len(ids)

    # ---- reads ------------------------------------------------------------

    def find_entity(self, name: str, kind: str | None = None) -> int | None:
        key = normalize(name)
        q, args = "SELECT id FROM entities WHERE key=?", [key]
        if kind:
            q, args = q + " AND kind=?", args + [kind]
        row = self.db.execute(q + " ORDER BY id LIMIT 1", args).fetchone()
        if row:
            return row["id"]
        q = "SELECT e.id FROM aliases a JOIN entities e ON e.id=a.entity_id WHERE a.key=?"
        args = [key]
        if kind:
            q, args = q + " AND e.kind=?", args + [kind]
        row = self.db.execute(q + " LIMIT 1", args).fetchone()
        return row["id"] if row else None

    def list_entities(self) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT e.id, e.kind, e.name, e.photo_image_id, COUNT(m.capture_id) AS mentions FROM entities e"
            " LEFT JOIN mentions m ON m.entity_id=e.id GROUP BY e.id ORDER BY e.name")]

    def _capture_dict(self, row: sqlite3.Row) -> dict:
        d = dict(row)
        d.pop("screenshot", None)
        for k in ("tags", "identifiers", "sensitive"):
            d[k] = json.loads(d[k])
        d["images"] = [dict(r) for r in self.db.execute(
            "SELECT id, mime, role, source_url, sha FROM images WHERE capture_id=? ORDER BY id", (d["id"],))]
        return d

    def get_capture(self, capture_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM captures WHERE id=?", (capture_id,)).fetchone()
        if row is None:
            return None
        d = self._capture_dict(row)
        d["entities"] = [dict(r) for r in self.db.execute(
            "SELECT e.id, e.name, e.kind FROM mentions m JOIN entities e ON e.id=m.entity_id WHERE m.capture_id=?",
            (capture_id,))]
        return d

    def list_captures(self) -> list[dict]:
        return [self.get_capture(r["id"]) for r in self.db.execute("SELECT id FROM captures ORDER BY captured_at")]

    def get_entity(self, entity_id: int) -> dict | None:
        row = self.db.execute(
            "SELECT id, kind, name, created_at, photo_image_id FROM entities WHERE id=?", (entity_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["aliases"] = [r["alias"] for r in self.db.execute(
            "SELECT alias FROM aliases WHERE entity_id=?", (entity_id,))]
        d["mentions"] = [self._capture_dict(r) for r in self.db.execute(
            "SELECT c.* FROM mentions m JOIN captures c ON c.id=m.capture_id WHERE m.entity_id=?"
            " ORDER BY c.captured_at DESC", (entity_id,))]
        d["images"] = [img for m in d["mentions"] for img in m["images"]]
        d["relations"] = [dict(r) for r in self.db.execute(
            "SELECT r.type, r.capture_id, r.created_at, 'out' AS direction, e.id AS other_id, e.name AS other,"
            " e.kind AS other_kind FROM relations r JOIN entities e ON e.id=r.dst WHERE r.src=?"
            " UNION ALL "
            "SELECT r.type, r.capture_id, r.created_at, 'in', e.id, e.name, e.kind"
            " FROM relations r JOIN entities e ON e.id=r.src WHERE r.dst=?",
            (entity_id, entity_id))]
        return d

    def evidence(self, now: datetime | None = None) -> list[tuple[int, int, str, int]]:
        """(a, b, kind, age_days) tuples for tie scoring."""
        now = now or _now()

        def age(iso: str) -> int:
            return max(0, (now - datetime.fromisoformat(iso)).days)

        out = []
        for r in self.db.execute(
            "SELECT m1.entity_id a, m2.entity_id b, c.captured_at t FROM mentions m1"
            " JOIN mentions m2 ON m1.capture_id=m2.capture_id AND m1.entity_id < m2.entity_id"
            " JOIN captures c ON c.id=m1.capture_id"
        ):
            out.append((r["a"], r["b"], "co_mention", age(r["t"])))
        for r in self.db.execute("SELECT src, dst, type, created_at FROM relations"):
            out.append((r["src"], r["dst"], "explicit", age(r["created_at"])))
        return out

    def relation_types(self) -> dict[tuple[int, int], set[str]]:
        out: dict[tuple[int, int], set[str]] = {}
        for r in self.db.execute("SELECT src, dst, type FROM relations"):
            key = (min(r["src"], r["dst"]), max(r["src"], r["dst"]))
            out.setdefault(key, set()).add(r["type"])
        return out
