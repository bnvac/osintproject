"""Fictional sample network so a new user sees a working graph in one click.

Every name here is invented, every URL is on example.com/.org, and every
capture is tagged "sample" so `clear_sample` removes exactly this data.
Avatars are generated identicons, not photos of anyone.
"""

from __future__ import annotations

import hashlib
import struct
import zlib
from datetime import datetime, timedelta, timezone

from .store import Store

SAMPLE_TAG = "sample"

_P, _O, _L, _T = "person", "org", "place", "topic"

# (days ago, url, title, text, entities, relations)
_CAPTURES = [
    (3, "https://example.com/northwind/team", "Northwind Labs: leadership",
     "Maya Chen leads product at Northwind Labs. Hannah Becker joined the advisory board this spring.",
     [("Maya Chen", _P), ("Northwind Labs", _O), ("Hannah Becker", _P)],
     [("Maya Chen", "works_at", "Northwind Labs"), ("Hannah Becker", "advises", "Northwind Labs")]),
    (12, "https://example.com/kestrel/press/series-a", "Kestrel Robotics Inc raises Series A",
     "Kestrel Robotics Inc, founded by Theo Okafor, closed a Series A led by Harbor & Pine Ventures. "
     "Partner Priya Raman joins the board.",
     [("Kestrel Robotics Inc", _O), ("Theo Okafor", _P), ("Harbor & Pine Ventures", _O), ("Priya Raman", _P)],
     [("Theo Okafor", "founded", "Kestrel Robotics Inc"), ("Harbor & Pine Ventures", "invested_in", "Kestrel Robotics Inc"),
      ("Priya Raman", "works_at", "Harbor & Pine Ventures"), ("Priya Raman", "board_member_of", "Kestrel Robotics Inc")]),
    (30, "https://example.org/events/boston-robotics-meetup", "Boston Robotics Meetup: speakers",
     "Speakers: Maya Chen (Northwind Labs) and Lucas Ferreira on field robotics in Boston.",
     [("Maya Chen", _P), ("Lucas Ferreira", _P), ("Boston", _L), ("Field Robotics", _T)],
     [("Lucas Ferreira", "knows", "Maya Chen"), ("Lucas Ferreira", "met_at", "Boston")]),
    (45, "https://example.com/kestrel/about", "Kestrel Robotics Inc: about",
     "Sam Rivera runs operations and reports to Theo Okafor. Lucas Ferreira consults on navigation.",
     [("Sam Rivera", _P), ("Theo Okafor", _P), ("Lucas Ferreira", _P), ("Kestrel Robotics Inc", _O)],
     [("Sam Rivera", "reports_to", "Theo Okafor"), ("Sam Rivera", "works_at", "Kestrel Robotics Inc"),
      ("Lucas Ferreira", "client_of", "Kestrel Robotics Inc")]),
    (90, "https://example.com/brightline/portfolio", "Brightline Capital LLC portfolio",
     "Brightline Capital LLC backs Northwind Labs. Ava Lindqvist is the partner on the deal.",
     [("Brightline Capital LLC", _O), ("Northwind Labs", _O), ("Ava Lindqvist", _P)],
     [("Brightline Capital LLC", "invested_in", "Northwind Labs"), ("Ava Lindqvist", "works_at", "Brightline Capital LLC")]),
    (150, "https://example.org/blog/field-robotics-panel", "Panel recap: the state of field robotics",
     "Ava Lindqvist and Priya Raman debated field robotics funding.",
     [("Ava Lindqvist", _P), ("Priya Raman", _P), ("Field Robotics", _T)],
     [("Ava Lindqvist", "knows", "Priya Raman")]),
]

_PALETTE = [(110, 168, 254), (242, 184, 75), (99, 197, 138), (195, 139, 242), (255, 133, 133), (94, 204, 214)]


def _png(width: int, height: int, rows: list[bytes]) -> bytes:
    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))

    raw = b"".join(b"\x00" + r for r in rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def identicon_png(seed: str, size: int = 96, cells: int = 5) -> bytes:
    """Symmetric 5x5 identicon, deterministic per seed."""
    h = hashlib.sha256(seed.encode()).digest()
    fg = _PALETTE[h[0] % len(_PALETTE)]
    bg = (23, 26, 33)
    half = (cells + 1) // 2
    grid = [[(h[1 + r * half + c] & 1) == 1 for c in range(half)] for r in range(cells)]
    grid = [row + row[: cells - half][::-1] for row in grid]
    px = size // cells
    rows = []
    for y in range(px * cells):
        line = bytearray()
        for x in range(px * cells):
            line += bytes(fg if grid[y // px][x // px] else bg)
        rows.append(bytes(line))
    return _png(px * cells, px * cells, rows)


def sample_loaded(store: Store) -> bool:
    return bool(store.capture_ids_with_tag(SAMPLE_TAG))


def load_sample(store: Store, now: datetime | None = None) -> int:
    if sample_loaded(store):
        return 0
    now = now or datetime.now(timezone.utc)
    photographed: set[str] = set()
    for days, url, title, text, ents, rels in _CAPTURES:
        images = []
        for name, kind in ents:
            if kind == _P and name not in photographed:
                photographed.add(name)
                images.append({"data": identicon_png(name), "mime": "image/png", "role": "photo", "entity": name})
        store.add_capture(
            url=url, title=title, text=text, kind="sample", tags=[SAMPLE_TAG],
            note="Sample data. Remove it any time with “Clear sample data”.",
            entities=[{"name": n, "kind": k} for n, k in ents],
            relations=[{"src": a, "type": t, "dst": b} for a, t, b in rels],
            images=images, captured_at=now - timedelta(days=days),
        )
    return len(_CAPTURES)


def clear_sample(store: Store) -> int:
    return store.delete_captures(store.capture_ids_with_tag(SAMPLE_TAG))
