"""Local HTTP API + graph UI. Standard library only.

Every /api route needs the bearer token. CORS is granted only to browser
extension origins (by scheme), so ordinary websites cannot read or write.
"""

from __future__ import annotations

import hmac
import importlib.resources
import json
import logging
import threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import sample
from .config import Config
from .extract import extract_identifiers, redact_hard_identifiers, sensitive_categories, suggest_entities
from .imaging import ImageError, decode_data_url, strip_metadata
from .scoring import strongest_path, tie_strengths
from .store import KINDS, Store
from .vault import export_vault

log = logging.getLogger("tieline.server")
MAX_IMAGES = 20


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def build_graph(store: Store, cfg: Config, now: datetime | None = None) -> dict:
    strengths = tie_strengths(
        store.evidence(now=now or datetime.now(timezone.utc)),
        explicit_weight=cfg.scoring.explicit_weight,
        co_mention_weight=cfg.scoring.co_mention_weight,
        half_life_days=cfg.scoring.half_life_days,
    )
    types = store.relation_types()
    nodes = [{"id": e["id"], "name": e["name"], "kind": e["kind"], "mentions": e["mentions"],
              "photo_image_id": e["photo_image_id"]}
             for e in store.list_entities()]
    edges = [{"source": a, "target": b, "strength": round(s, 4),
              "types": sorted(types.get((min(a, b), max(a, b)), ()))}
             for (a, b), s in strengths.items()]
    return {"nodes": nodes, "edges": edges}


def prepare_image(item, default_role: str = "photo") -> dict:
    """Decode a data: URL, verify the real format, strip EXIF/XMP/comments."""
    if isinstance(item, str):
        item = {"data": item}
    if not isinstance(item, dict):
        raise ApiError(400, "each image must be an object with a data: URL in 'data'")
    try:
        mime, data = decode_data_url(item.get("data"))
        data = strip_metadata(data, mime)
    except ImageError as e:
        raise ApiError(400, str(e)) from None
    src = item.get("source_url")
    entity = item.get("entity")
    if src is not None and not isinstance(src, str) or entity is not None and not isinstance(entity, str):
        raise ApiError(400, "image source_url and entity must be strings")
    return {"data": data, "mime": mime, "role": item.get("role") or default_role,
            "source_url": src or None, "entity": entity or None}


def _str_list(v, name) -> list[str]:
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ApiError(400, f"{name} must be a list of strings")
    return v


def prepare_capture(payload: dict, cfg: Config) -> dict:
    """Validate, redact and classify an incoming capture. Returns kwargs for Store.add_capture."""
    if not isinstance(payload, dict):
        raise ApiError(400, "body must be a JSON object")
    url = payload.get("url")
    if not isinstance(url, str) or not url.strip():
        raise ApiError(400, "url is required")
    fields = {}
    for k in ("title", "text", "note", "kind"):
        v = payload.get(k, "")
        if not isinstance(v, str):
            raise ApiError(400, f"{k} must be a string")
        fields[k] = redact_hard_identifiers(v)
    entities = payload.get("entities", [])
    relations = payload.get("relations", [])
    if not isinstance(entities, list) or not all(
        isinstance(e, dict) and isinstance(e.get("name"), str) and e.get("kind") in KINDS for e in entities
    ):
        raise ApiError(400, f"entities must be a list of {{name, kind}} with kind in {', '.join(KINDS)}")
    if not isinstance(relations, list) or not all(
        isinstance(r, dict) and isinstance(r.get("src"), str) and isinstance(r.get("dst"), str) for r in relations
    ):
        raise ApiError(400, "relations must be a list of {src, dst, type}")

    categories = sensitive_categories(" ".join((fields["title"], fields["text"], fields["note"])))
    if categories and cfg.privacy.sensitive_policy == "block":
        raise ApiError(422, f"capture touches sensitive categories: {', '.join(sorted(categories))}; policy is block")

    raw_images = payload.get("images") or []
    if not isinstance(raw_images, list):
        raise ApiError(400, "images must be a list")
    if payload.get("screenshot"):
        raw_images = [*raw_images, {"data": payload["screenshot"], "role": "screenshot"}]
    if len(raw_images) > MAX_IMAGES:
        raise ApiError(400, f"at most {MAX_IMAGES} images per capture")
    images = [prepare_image(i) for i in raw_images]
    return dict(
        url=url.strip(),
        title=fields["title"],
        text=fields["text"],
        note=fields["note"],
        kind=fields["kind"] or "selection",
        tags=_str_list(payload.get("tags"), "tags"),
        identifiers=extract_identifiers(fields["text"] + "\n" + fields["note"]),
        sensitive=sorted(categories),
        images=images,
        entities=[{"name": e["name"], "kind": e["kind"]} for e in entities],
        relations=[{"src": r["src"], "dst": r["dst"], "type": str(r.get("type") or "related_to")} for r in relations],
    )


class TielineServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, cfg: Config, token: str):
        self.cfg = cfg
        self.token = token
        self.lock = threading.Lock()
        self.store = Store(cfg.paths.data_dir / "tieline.sqlite3", cfg.paths.data_dir / "media")
        if cfg.privacy.retention_days:
            n = self.store.purge(cfg.privacy.retention_days)
            if n:
                log.info("retention: purged %d captures older than %d days", n, cfg.privacy.retention_days)
        super().__init__((cfg.server.host, cfg.server.port), Handler)

    def server_close(self) -> None:
        super().server_close()
        self.store.close()


class Handler(BaseHTTPRequestHandler):
    server: TielineServer
    server_version = "tieline"
    sys_version = ""

    def log_message(self, fmt, *args):  # keep query strings (names) out of logs
        pass

    # ---- plumbing ---------------------------------------------------------

    def _cors(self) -> None:
        origin = self.headers.get("Origin", "")
        scheme = origin.split("://", 1)[0] if "://" in origin else ""
        if scheme and scheme in self.server.cfg.server.allowed_origin_schemes:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Vary", "Origin")

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self._cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        route = "/".join(urlsplit(self.path).path.split("/")[:3])  # no ids, no query strings
        log.info("%s %s %d", self.command, route, status)

    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(obj, default=str).encode(), "application/json")

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        supplied = header[7:] if header.startswith("Bearer ") else ""
        return hmac.compare_digest(supplied.encode(), self.server.token.encode())

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ApiError(400, "bad Content-Length") from None
        if length > self.server.cfg.server.max_body_bytes:
            raise ApiError(413, f"body exceeds {self.server.cfg.server.max_body_bytes} bytes")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            raise ApiError(400, "body is not valid JSON") from None

    def _dispatch(self) -> None:
        parts = urlsplit(self.path)
        path = parts.path.rstrip("/") or "/"
        if self.command in ("GET", "HEAD") and path in ("/", "/index.html"):
            html = importlib.resources.files("tieline").joinpath("web/index.html").read_bytes()
            return self._send(200, html, "text/html; charset=utf-8")
        if not path.startswith("/api/"):
            return self._json(404, {"error": "not found"})
        if not self._authorized():
            # drain body so the client sees the 401 rather than a reset
            if self.command == "POST":
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if 0 < length <= self.server.cfg.server.max_body_bytes:
                        self.rfile.read(length)
                except ValueError:
                    pass
            return self._json(401, {"error": "missing or invalid token"})
        try:
            with self.server.lock:
                status, obj = self._route(self.command, path.split("/")[2:], parse_qs(parts.query))
        except ApiError as e:
            return self._json(e.status, {"error": str(e)})
        except ValueError as e:
            return self._json(400, {"error": str(e)})
        except Exception:
            log.exception("unhandled error on %s %s", self.command, "/".join(path.split("/")[:3]))
            return self._json(500, {"error": "internal error; see server log"})
        if isinstance(obj, tuple):  # raw file
            return self._send(status, obj[0], obj[1], {
                "Content-Security-Policy": "default-src 'none'",
                "Cache-Control": "private, max-age=86400",
            })
        return self._json(status, obj)

    def _route(self, method: str, seg: list[str], q: dict):
        store, cfg = self.server.store, self.server.cfg

        def entity_id(raw: str) -> int:
            if not raw.isdigit():
                raise ApiError(404, "no such entity")
            return int(raw)

        match method, seg:
            case "GET", ["health"]:
                return 200, {"ok": True}
            case "GET", ["graph"]:
                return 200, build_graph(store, cfg)
            case "GET", ["entities"]:
                return 200, {"entities": store.list_entities()}
            case "GET", ["entities", eid]:
                ent = store.get_entity(entity_id(eid))
                if ent is None:
                    raise ApiError(404, "no such entity")
                return 200, ent
            case "DELETE", ["entities", eid]:
                if store.get_entity(entity_id(eid)) is None:
                    raise ApiError(404, "no such entity")
                return 200, store.forget_entity(int(eid))
            case "POST", ["entities", "merge"]:
                b = self._body()
                store.merge_entities(int(b.get("keep", 0)), int(b.get("drop", 0)))
                return 200, {"ok": True}
            case "POST", ["extract"]:
                b = self._body()
                text = redact_hard_identifiers(str(b.get("text", "")))
                return 200, {
                    "entities": suggest_entities(text),
                    "identifiers": extract_identifiers(text),
                    "sensitive": sorted(sensitive_categories(text)),
                }
            case "POST", ["captures"]:
                kwargs = prepare_capture(self._body(), cfg)
                result = store.add_capture(**kwargs)
                if cfg.privacy.retention_days:
                    store.purge(cfg.privacy.retention_days)
                result["sensitive"] = kwargs["sensitive"]
                return 201, result
            case "GET", ["captures", cid] if cid.isdigit():
                cap = store.get_capture(int(cid))
                if cap is None:
                    raise ApiError(404, "no such capture")
                return 200, cap
            case "GET", ["images", iid] if iid.isdigit():
                found = store.image_file(int(iid))
                if found is None or not found[0].exists():
                    raise ApiError(404, "no such image")
                return 200, (found[0].read_bytes(), found[1])
            case "POST", ["entities", eid, "photo"]:
                ent = store.get_entity(entity_id(eid))
                if ent is None:
                    raise ApiError(404, "no such entity")
                b = self._body()
                if "image_id" in b:
                    iid = b["image_id"]
                    if not isinstance(iid, int) or store.image_file(iid) is None:
                        raise ApiError(404, "no such image")
                    store.set_entity_photo(ent["id"], iid)
                    return 200, {"image_id": iid}
                image = prepare_image(b, default_role="photo")
                image["entity"] = ent["name"]
                filename = str(b.get("filename") or "photo")[:200]
                result = store.add_capture(
                    url=f"upload:{filename}", title=f"Photo of {ent['name']}", kind="upload",
                    entities=[{"name": ent["name"], "kind": ent["kind"]}], images=[image],
                )
                return 201, {"capture_id": result["id"], "image_id": result["image_ids"][0]}
            case "GET", ["path"]:
                a = store.find_entity((q.get("from") or [""])[0])
                b = store.find_entity((q.get("to") or [""])[0])
                if a is None or b is None:
                    raise ApiError(404, "both 'from' and 'to' must name known entities")
                g = build_graph(store, cfg)
                strengths = {(e["source"], e["target"]): e["strength"] for e in g["edges"]}
                ids = strongest_path(strengths, a, b)
                byid = {n["id"]: n for n in g["nodes"]}
                return 200, {"path": [byid[i] for i in ids] if ids else None}
            case "GET", ["sample"]:
                return 200, {"loaded": sample.sample_loaded(store)}
            case "POST", ["sample"]:
                return 201, {"captures": sample.load_sample(store)}
            case "DELETE", ["sample"]:
                return 200, {"captures_removed": sample.clear_sample(store)}
            case "POST", ["export"]:
                if cfg.paths.vault_dir is None:
                    raise ApiError(400, "paths.vault_dir is not configured")
                b = self._body()
                include = bool(b.get("include_sensitive", cfg.privacy.export_sensitive))
                return 200, export_vault(store, cfg.paths.vault_dir, include_sensitive=include)
        raise ApiError(404, "not found")

    def do_GET(self):
        self._dispatch()

    def do_HEAD(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def do_DELETE(self):
        self._dispatch()

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()


def make_server(cfg: Config, token: str) -> TielineServer:
    return TielineServer(cfg, token)
