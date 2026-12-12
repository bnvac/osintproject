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
SCHEMA_VERSION = 3
UPDATE_STATUSES = ("pending", "accepted", "dismissed")
RESEARCH_STATUSES = ("running", "done", "stopped")
WATCH_KINDS = ("rss", "page", "edgar")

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
    captured_at TEXT NOT NULL,
    import_key TEXT   -- stable id of an imported record, so re-imports do not duplicate
);
CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    photo_image_id INTEGER REFERENCES images(id) ON DELETE SET NULL,
    tone TEXT,        -- outreach tone override for this person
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
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    entity_id INTEGER REFERENCES entities(id) ON DELETE CASCADE,
    interval_hours INTEGER NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_checked TEXT,
    last_error TEXT,
    state TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject TEXT NOT NULL,
    subject_kind TEXT NOT NULL DEFAULT 'person',
    context TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    pages INTEGER NOT NULL DEFAULT 0,
    findings INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS updates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_id INTEGER REFERENCES watches(id) ON DELETE CASCADE,
    research_id INTEGER REFERENCES research(id) ON DELETE SET NULL,
    origin TEXT NOT NULL DEFAULT 'watch',   -- watch | research | agent:<name>
    category TEXT,
    proposal TEXT NOT NULL DEFAULT '{}',    -- entities and relations to add on accept
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    entity_ids TEXT NOT NULL DEFAULT '[]',
    fingerprint TEXT NOT NULL UNIQUE,
    found_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    capture_id INTEGER REFERENCES captures(id) ON DELETE SET NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS captures_import_key ON captures(import_key) WHERE import_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS updates_status ON updates(status, found_at);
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
        self.db.execute("PRAGMA busy_timeout = 5000")
        self.db.execute("PRAGMA journal_mode = WAL")      # readers (agents, UI) do not block imports
        self.db.execute("PRAGMA synchronous = NORMAL")
        self._migrate()

    def _migrate(self) -> None:
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version >= SCHEMA_VERSION:
            self.db.execute("PRAGMA foreign_keys = ON")
            return
        def cols(table: str) -> set[str]:
            return {r["name"] for r in self.db.execute(f"PRAGMA table_info({table})")}

        ent, caps, upd = cols("entities"), cols("captures"), cols("updates")
        if ent and "photo_image_id" not in ent:
            self.db.execute("ALTER TABLE entities ADD COLUMN photo_image_id INTEGER REFERENCES images(id) ON DELETE SET NULL")
        if ent and "tone" not in ent:
            self.db.execute("ALTER TABLE entities ADD COLUMN tone TEXT")
        if caps and "import_key" not in caps:
            self.db.execute("ALTER TABLE captures ADD COLUMN import_key TEXT")
        if upd and "research_id" not in upd:
            self.db.execute("ALTER TABLE updates ADD COLUMN research_id INTEGER REFERENCES research(id) ON DELETE SET NULL")
            self.db.execute("ALTER TABLE updates ADD COLUMN origin TEXT NOT NULL DEFAULT 'watch'")
            self.db.execute("ALTER TABLE updates ADD COLUMN category TEXT")
            self.db.execute("ALTER TABLE updates ADD COLUMN proposal TEXT NOT NULL DEFAULT '{}'")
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
        import_key: str | None = None,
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
                    "INSERT INTO captures (url, title, text, note, kind, tags, identifiers, sensitive, captured_at,"
                    " import_key) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (url, title, text, note, kind, json.dumps(list(tags)), json.dumps(identifiers or {}),
                     json.dumps(sorted(set(sensitive))), when, import_key),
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
        """Remove an entity, its links, watches and updates about it, and any capture left about nobody."""
        with self.db:
            caps = [r["capture_id"] for r in self.db.execute(
                "SELECT capture_id FROM mentions WHERE entity_id=?", (entity_id,))]
            self.db.execute("DELETE FROM updates WHERE EXISTS (SELECT 1 FROM json_each(updates.entity_ids)"
                            " WHERE value = ?)", (entity_id,))
            self.db.execute("DELETE FROM entities WHERE id=?", (entity_id,))
            if self._self_id() == entity_id:
                self.db.execute("DELETE FROM settings WHERE key='self'")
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
                " (SELECT photo_image_id FROM entities WHERE id=?)),"
                " tone = COALESCE(tone, (SELECT tone FROM entities WHERE id=?)) WHERE id=?", (drop_id, drop_id, keep_id))
            self.db.execute("UPDATE watches SET entity_id=? WHERE entity_id=?", (keep_id, drop_id))
            for row in self.db.execute("SELECT id, entity_ids FROM updates").fetchall():
                ids = json.loads(row["entity_ids"])
                if drop_id in ids:
                    ids = sorted({keep_id if i == drop_id else i for i in ids})
                    self.db.execute("UPDATE updates SET entity_ids=? WHERE id=?", (json.dumps(ids), row["id"]))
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
            " AND id IS NOT (SELECT json_extract(value, '$.entity_id') FROM settings WHERE key='self')"
        )

    def purge(self, older_than_days: int, now: datetime | None = None) -> int:
        """Retention: drop captures older than N days, then entities with no evidence left."""
        now = now or _now()
        cutoff = _iso(now - timedelta(days=older_than_days))
        with self.db:
            ids = [r["id"] for r in self.db.execute("SELECT id FROM captures WHERE captured_at < ?", (cutoff,))]
            removed = self._delete_captures(ids)
            self._delete_orphan_entities()
            self.db.execute("DELETE FROM updates WHERE status != 'accepted' AND found_at < ?", (cutoff,))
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
            "SELECT id, kind, name, created_at, photo_image_id, tone FROM entities WHERE id=?", (entity_id,)).fetchone()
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

    # ---- settings and you ----------------------------------------------------

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        with self.db:
            self.db.execute("INSERT INTO settings (key, value) VALUES (?,?)"
                            " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    def _self_id(self) -> int | None:
        me = self.get_setting("self")
        return me.get("entity_id") if isinstance(me, dict) else None

    def get_self(self) -> dict | None:
        me = self.get_setting("self")
        if not isinstance(me, dict) or not self.db.execute(
                "SELECT 1 FROM entities WHERE id=?", (me.get("entity_id"),)).fetchone():
            return None
        return {"name": me["name"], "emails": me.get("emails", []), "entity_id": me["entity_id"]}

    def set_self(self, name: str, emails: list[str] | None = None) -> int:
        """Make NAME the person at the centre of the graph. Renames, or adopts an existing entity."""
        name = name.strip()
        key = normalize(name)
        if not key:
            raise ValueError("your name must not be empty")
        current = self.get_self()
        emails = [e.strip().lower() for e in (emails if emails is not None else (current or {}).get("emails", []))
                  if e.strip()]
        existing = self.find_entity(name, "person")
        when = _iso(_now())
        if current is None:
            eid = existing or self.db.execute(
                "INSERT INTO entities (kind, name, key, created_at) VALUES ('person',?,?,?)", (name, key, when)).lastrowid
        else:
            eid = current["entity_id"]
            if existing is not None and existing != eid:
                self.merge_entities(eid, existing)
            with self.db:
                self.db.execute("UPDATE entities SET name=?, key=? WHERE id=?", (name, key, eid))
        self.set_setting("self", {"name": name, "emails": emails, "entity_id": eid})
        return eid

    def set_entity_tone(self, entity_id: int, tone: str | None) -> None:
        with self.db:
            self.db.execute("UPDATE entities SET tone=? WHERE id=?", (tone, entity_id))

    def capture_by_import_key(self, key: str) -> int | None:
        row = self.db.execute("SELECT id FROM captures WHERE import_key=?", (key,)).fetchone()
        return row["id"] if row else None

    # ---- watches and updates ---------------------------------------------------

    def _watch_dict(self, row: sqlite3.Row) -> dict:
        d = dict(row)
        d["enabled"] = bool(d["enabled"])
        d["state"] = json.loads(d["state"])
        return d

    def add_watch(self, *, kind: str, target: str, label: str, entity_id: int | None, interval_hours: int) -> int:
        if kind not in WATCH_KINDS:
            raise ValueError(f"watch kind must be one of {', '.join(WATCH_KINDS)}")
        with self.db:
            return self.db.execute(
                "INSERT INTO watches (kind, target, label, entity_id, interval_hours, created_at) VALUES (?,?,?,?,?,?)",
                (kind, target, label, entity_id, interval_hours, _iso(_now()))).lastrowid

    def get_watch(self, watch_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM watches WHERE id=?", (watch_id,)).fetchone()
        return self._watch_dict(row) if row else None

    def list_watches(self) -> list[dict]:
        return [self._watch_dict(r) for r in self.db.execute(
            "SELECT w.*, e.name AS entity_name FROM watches w LEFT JOIN entities e ON e.id=w.entity_id ORDER BY w.id")]

    def due_watches(self, now: datetime) -> list[dict]:
        out = []
        for w in self.list_watches():
            if not w["enabled"]:
                continue
            last = datetime.fromisoformat(w["last_checked"]) if w["last_checked"] else None
            if last is None or now - last >= timedelta(hours=w["interval_hours"]):
                out.append(w)
        return out

    def record_watch_check(self, watch_id: int, when: datetime, state: dict, error: str | None) -> None:
        with self.db:
            self.db.execute("UPDATE watches SET last_checked=?, state=?, last_error=? WHERE id=?",
                            (_iso(when), json.dumps(state), error, watch_id))

    def mark_watch_due(self, watch_id: int) -> None:
        with self.db:
            self.db.execute("UPDATE watches SET last_checked=NULL WHERE id=?", (watch_id,))

    def set_watch_enabled(self, watch_id: int, enabled: bool) -> None:
        with self.db:
            self.db.execute("UPDATE watches SET enabled=? WHERE id=?", (int(enabled), watch_id))

    def delete_watch(self, watch_id: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM watches WHERE id=?", (watch_id,))

    def add_update(self, watch_id: int | None, *, url: str, title: str, summary: str, entity_ids: list[int],
                   fingerprint: str, found_at: datetime, research_id: int | None = None, origin: str = "watch",
                   category: str | None = None, proposal: dict | None = None) -> int | None:
        """A finding for you to review. Returns None when this fingerprint was already recorded."""
        with self.db:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO updates (watch_id, research_id, origin, category, proposal, url, title, summary,"
                " entity_ids, fingerprint, found_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (watch_id, research_id, origin, category, json.dumps(proposal or {}), url, title, summary,
                 json.dumps(sorted(set(entity_ids))), fingerprint, _iso(found_at)))
            return cur.lastrowid if cur.rowcount else None

    def _update_dict(self, row: sqlite3.Row) -> dict:
        d = dict(row)
        d["proposal"] = json.loads(d.get("proposal") or "{}")
        ids = json.loads(d.pop("entity_ids"))
        d["entities"] = [dict(r) for r in self.db.execute(
            f"SELECT id, name, kind FROM entities WHERE id IN ({','.join('?' * len(ids))}) ORDER BY name", ids)] if ids else []
        return d

    def get_update(self, update_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM updates WHERE id=?", (update_id,)).fetchone()
        return self._update_dict(row) if row else None

    def list_updates(self, status: str = "pending", limit: int = 200) -> list[dict]:
        if status not in UPDATE_STATUSES:
            raise ValueError(f"status must be one of {', '.join(UPDATE_STATUSES)}")
        return [self._update_dict(r) for r in self.db.execute(
            "SELECT u.*, w.label AS watch_label, r.subject AS research_subject FROM updates u"
            " LEFT JOIN watches w ON w.id=u.watch_id LEFT JOIN research r ON r.id=u.research_id"
            " WHERE u.status=? ORDER BY u.found_at DESC, u.id DESC LIMIT ?", (status, limit))]

    def set_update_status(self, update_id: int, status: str, capture_id: int | None = None) -> None:
        if status not in UPDATE_STATUSES:
            raise ValueError(f"status must be one of {', '.join(UPDATE_STATUSES)}")
        with self.db:
            self.db.execute("UPDATE updates SET status=?, capture_id=COALESCE(?, capture_id) WHERE id=?",
                            (status, capture_id, update_id))

    def entities_for_matching(self) -> list[dict]:
        """People and organisations with their aliases, for matching watch results."""
        aliases: dict[int, list[str]] = {}
        for r in self.db.execute("SELECT entity_id, alias FROM aliases"):
            aliases.setdefault(r["entity_id"], []).append(r["alias"])
        return [{"id": r["id"], "name": r["name"], "kind": r["kind"], "aliases": aliases.get(r["id"], [])}
                for r in self.db.execute("SELECT id, name, kind FROM entities WHERE kind IN ('person', 'org')")]

    # ---- research runs ---------------------------------------------------------------

    def _research_dict(self, row: sqlite3.Row) -> dict:
        d = dict(row)
        d["state"] = json.loads(d["state"])
        return d

    def add_research(self, *, subject: str, subject_kind: str, context: str, state: dict,
                     status: str = "running") -> int:
        when = _iso(_now())
        with self.db:
            return self.db.execute(
                "INSERT INTO research (subject, subject_kind, context, status, state, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?)", (subject, subject_kind, context, status, json.dumps(state), when, when)
            ).lastrowid

    def get_research(self, research_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM research WHERE id=?", (research_id,)).fetchone()
        return self._research_dict(row) if row else None

    def list_research(self, limit: int = 50) -> list[dict]:
        return [self._research_dict(r) for r in self.db.execute(
            "SELECT * FROM research ORDER BY id DESC LIMIT ?", (limit,))]

    def save_research(self, research_id: int, *, status: str, state: dict, pages: int, findings: int,
                      error: str | None = None) -> None:
        if status not in RESEARCH_STATUSES:
            raise ValueError(f"status must be one of {', '.join(RESEARCH_STATUSES)}")
        with self.db:
            self.db.execute("UPDATE research SET status=?, state=?, pages=?, findings=?, error=?, updated_at=?"
                            " WHERE id=?", (status, json.dumps(state), pages, findings, error, _iso(_now()), research_id))
