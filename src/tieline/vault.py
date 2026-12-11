"""Export the graph as an Obsidian vault folder.

Notes live under <vault>/Tieline/. Obsidian's graph view then draws the map
from the [[wikilinks]]. Only files carrying `tieline: managed` frontmatter
are ever rewritten or removed, so hand-written notes are safe.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from .store import Store

ROOT = "Tieline"
FOLDERS = {"person": "People", "org": "Orgs", "place": "Places", "topic": "Topics"}
MARKER = "tieline: managed"
ATTACHMENT = re.compile(r"^[0-9a-f]{32}\.(png|jpg|webp|gif)$")  # names we own in Attachments/
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_name(name: str, limit: int = 80) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|#^\[\]\x00-\x1f]+', "-", name).strip(" .-")[:limit].strip(" .-")
    if cleaned.split(".")[0].upper() in _WINDOWS_RESERVED:
        cleaned = "_" + cleaned
    return cleaned or "untitled"


def _link(kind: str, name: str) -> str:
    return f"[[{ROOT}/{FOLDERS[kind]}/{safe_name(name)}|{name}]]"


def _capture_stem(c: dict) -> str:
    return f"{c['captured_at'][:10]} {safe_name(c['title'] or c['url'], 60)} ({c['id']})"


def _yaml_str(v: str) -> str:
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'


def export_vault(store: Store, vault_dir: Path, include_sensitive: bool = False) -> dict[str, int]:
    root = Path(vault_dir) / ROOT
    written: set[Path] = set()
    attachments: set[Path] = set()

    def emit(path: Path, body: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        written.add(path)

    def attach(image: dict) -> str | None:
        """Copy an image into Attachments/ (once) and return its vault path for an embed."""
        found = store.image_file(image["id"])
        if found is None or not found[0].exists():
            return None
        src, _ = found
        dest = root / "Attachments" / src.name
        if dest not in attachments:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists() or dest.stat().st_size != src.stat().st_size:
                shutil.copyfile(src, dest)
            attachments.add(dest)
        return f"{ROOT}/Attachments/{src.name}"

    visible = {c["id"]: c for c in store.list_captures() if include_sensitive or not c["sensitive"]}
    visible_images = {i["id"]: i for c in visible.values() for i in c["images"]}

    for c in visible.values():
        lines = [
            "---", MARKER, "type: capture", f"source: {_yaml_str(c['url'])}", f"captured: {c['captured_at']}",
            f"tags: [{', '.join(c['tags'])}]",
        ]
        if c["sensitive"]:
            lines.append(f"sensitive: [{', '.join(c['sensitive'])}]")
        lines += ["---", f"# {c['title'] or c['url']}", "", f"Source: <{c['url']}>", ""]
        if c["entities"]:
            lines += ["About: " + ", ".join(_link(e["kind"], e["name"]) for e in c["entities"]), ""]
        if c["note"]:
            lines += ["## Note", c["note"], ""]
        if c["text"]:
            lines += ["## Excerpt", *("> " + ln for ln in c["text"].splitlines()), ""]
        ids = c["identifiers"]
        for label in ("emails", "phones", "urls"):
            if ids.get(label):
                lines += [f"**{label.title()}:** " + ", ".join(ids[label]), ""]
        for image in c["images"]:
            ref = attach(image)
            if ref:
                cite = f" (from <{image['source_url']}>)" if image.get("source_url") else ""
                lines += [f"![[{ref}]]", f"*{image['role']}{cite}*", ""]
        emit(root / "Captures" / f"{_capture_stem(c)}.md", "\n".join(lines))

    for e in store.list_entities():
        ent = store.get_entity(e["id"])
        mentions = [m for m in ent["mentions"] if m["id"] in visible]
        rels = [r for r in ent["relations"] if r["capture_id"] is None or r["capture_id"] in visible]
        if not mentions and not rels:
            continue
        lines = ["---", MARKER, f"type: {ent['kind']}", f"aliases: [{', '.join(_yaml_str(a) for a in ent['aliases'])}]",
                 "---", f"# {ent['name']}", ""]
        photo = visible_images.get(ent["photo_image_id"])
        ref = attach(photo) if photo else None
        if ref:
            lines += [f"![[{ref}|160]]", ""]
        if rels:
            lines.append("## Connections")
            for r in rels:
                arrow = "→" if r["direction"] == "out" else "←"
                src = visible.get(r["capture_id"])
                cite = f" ([source]({src['url']}))" if src else ""
                lines.append(f"- {arrow} {r['type']}: {_link(r['other_kind'], r['other'])}{cite}")
            lines.append("")
        if mentions:
            lines.append("## Seen in")
            for m in mentions:
                lines.append(f"- {m['captured_at'][:10]} [[{ROOT}/Captures/{_capture_stem(m)}|{m['title'] or m['url']}]]"
                             f" <{m['url']}>")
            lines.append("")
        emit(root / FOLDERS[ent["kind"]] / f"{safe_name(ent['name'])}.md", "\n".join(lines))

    removed = 0
    if root.exists():
        for p in root.rglob("*.md"):
            if p not in written and MARKER in p.read_text(encoding="utf-8", errors="ignore")[:200]:
                p.unlink()
                removed += 1
        att_dir = root / "Attachments"
        if att_dir.exists():
            for p in att_dir.iterdir():
                if ATTACHMENT.match(p.name) and p not in attachments:
                    p.unlink()
                    removed += 1
    return {"written": len(written), "attachments": len(attachments), "removed": removed}
