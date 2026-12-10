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
    screenshot TEXT,
    captured_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (kind, key)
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
"""


def normalize(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", name.casefold())).strip()


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Store:
    def __init__(self, db_path: Path, screenshot_dir: Path):
        self.db_path = Path(db_path)
        self.screenshot_dir = Path(screenshot_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(_SCHEMA)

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
        screenshot: bytes | None = None,
        entities: list[dict] = (),
        relations: list[dict] = (),
        captured_at: datetime | None = None,
    ) -> dict[str, Any]:
        for e in entities:
            if e.get("kind") not in KINDS:
                raise ValueError(f"entity {e.get('name')!r}: kind must be one of {', '.join(KINDS)}")
            if not normalize(e.get("name", "")):
                raise ValueError("entity name must not be empty")
        when = _iso(captured_at or _now())
        shot_path = self._save_screenshot(screenshot) if screenshot else None
        try:
            with self.db:
                cur = self.db.execute(
                    "INSERT INTO captures (url, title, text, note, kind, tags, identifiers, sensitive, screenshot, captured_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (url, title, text, note, kind, json.dumps(list(tags)), json.dumps(identifiers or {}),
                     json.dumps(sorted(set(sensitive))), shot_path, when),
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
        except Exception:
            if shot_path:
                Path(shot_path).unlink(missing_ok=True)
            raise
        return {"id": cap_id, "entity_ids": ids}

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

    def _save_screenshot(self, data: bytes) -> str:
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        path = self.screenshot_dir / (hashlib.sha256(data).hexdigest()[:32] + ".png")
        if not path.exists():
            path.write_bytes(data)
        return str(path)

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
            self.db.execute("UPDATE OR IGNORE mentions SET entity_id=? WHERE entity_id=?", (keep_id, drop_id))
            self.db.execute("UPDATE relations SET src=? WHERE src=?", (keep_id, drop_id))
            self.db.execute("UPDATE relations SET dst=? WHERE dst=?", (keep_id, drop_id))
            self.db.execute("UPDATE OR IGNORE aliases SET entity_id=? WHERE entity_id=?", (keep_id, drop_id))
            self.db.execute("INSERT OR IGNORE INTO aliases VALUES (?,?,?)", (keep_id, drop["name"], drop["key"]))
            self.db.execute("DELETE FROM relations WHERE src=dst")
            self.db.execute("DELETE FROM entities WHERE id=?", (drop_id,))

    def purge(self, older_than_days: int, now: datetime | None = None) -> int:
        """Retention: drop captures older than N days, then entities with no evidence left."""
        now = now or _now()
        cutoff = _iso(now - timedelta(days=older_than_days))
        with self.db:
            ids = [r["id"] for r in self.db.execute("SELECT id FROM captures WHERE captured_at < ?", (cutoff,))]
            removed = self._delete_captures(ids)
            self.db.execute(
                "DELETE FROM entities WHERE id NOT IN (SELECT entity_id FROM mentions)"
                " AND id NOT IN (SELECT src FROM relations) AND id NOT IN (SELECT dst FROM relations)"
            )
        return removed

    def _delete_captures(self, ids: list[int]) -> int:
        for cid in ids:
            row = self.db.execute("SELECT screenshot FROM captures WHERE id=?", (cid,)).fetchone()
            self.db.execute("DELETE FROM captures WHERE id=?", (cid,))
            if row and row["screenshot"] and not self.db.execute(
                "SELECT 1 FROM captures WHERE screenshot=?", (row["screenshot"],)
            ).fetchone():
                Path(row["screenshot"]).unlink(missing_ok=True)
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
            "SELECT e.id, e.kind, e.name, COUNT(m.capture_id) AS mentions FROM entities e"
            " LEFT JOIN mentions m ON m.entity_id=e.id GROUP BY e.id ORDER BY e.name")]

    def _capture_dict(self, row: sqlite3.Row) -> dict:
        d = dict(row)
        for k in ("tags", "identifiers", "sensitive"):
            d[k] = json.loads(d[k])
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
        row = self.db.execute("SELECT id, kind, name, created_at FROM entities WHERE id=?", (entity_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d["aliases"] = [r["alias"] for r in self.db.execute(
            "SELECT alias FROM aliases WHERE entity_id=?", (entity_id,))]
        d["mentions"] = [self._capture_dict(r) for r in self.db.execute(
            "SELECT c.* FROM mentions m JOIN captures c ON c.id=m.capture_id WHERE m.entity_id=?"
            " ORDER BY c.captured_at DESC", (entity_id,))]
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
