"""Local HTTP API + graph UI. Standard library only.

Every /api route needs the bearer token. CORS is granted only to browser
extension origins (by scheme), so ordinary websites cannot read or write.
"""

from __future__ import annotations

import hmac
import secrets
import importlib.resources
import json
import logging
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import mcp, sample, service
from .config import Config
from .extract import extract_identifiers, redact_hard_identifiers, sensitive_categories, suggest_entities
from .scoring import strongest_path
from .service import ApiError, build_graph, prepare_capture, prepare_image
from .store import Store
from .vault import export_vault
from .watch import Watcher

log = logging.getLogger("tieline.server")


class TielineServer(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets another process bind a port that is already in use and take
    # requests meant for us. Claim the port exclusively there instead.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(self, cfg: Config, token: str):
        self.cfg = cfg
        self.token = token
        self.lock = threading.Lock()
        self.store = Store(cfg.paths.data_dir / "tieline.sqlite3", cfg.paths.data_dir / "media")
        if cfg.privacy.retention_days:
            n = self.store.purge(cfg.privacy.retention_days)
            if n:
                log.info("retention: purged %d captures older than %d days", n, cfg.privacy.retention_days)
        self.mcp_sessions: dict[str, dict] = {}
        self.watcher = None  # set before binding: a failed bind calls server_close()
        super().__init__((cfg.server.host, cfg.server.port), Handler)
        self.watcher = Watcher(self.store, cfg, self.lock) if cfg.watch.enabled else None
        if self.watcher:
            self.watcher.start()
            log.info("watchlists on: checking every %d minutes", cfg.watch.tick_minutes)

    def server_close(self) -> None:
        if self.watcher:
            self.watcher.stop()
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
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, Mcp-Session-Id, Mcp-Protocol-Version")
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

    def _drain(self) -> None:
        if self.command == "POST":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if 0 < length <= self.server.cfg.server.max_body_bytes:
                    self.rfile.read(length)
            except ValueError:
                pass

    def _mcp(self) -> None:
        """Streamable HTTP transport: POST one JSON-RPC message or batch, JSON back."""
        origin = self.headers.get("Origin", "")
        if origin and origin.split("://", 1)[0] not in self.server.cfg.server.allowed_origin_schemes:
            self._drain()
            return self._json(403, {"error": "origin not allowed"})
        if not self._authorized():
            self._drain()
            return self._send(401, b'{"error": "missing or invalid token"}', "application/json",
                              {"WWW-Authenticate": 'Bearer realm="tieline"'})
        if self.command != "POST":
            if self.command == "DELETE":
                self.server.mcp_sessions.pop(self.headers.get("Mcp-Session-Id", ""), None)
                return self._send(200, b"", "text/plain")
            return self._send(405, b"", "text/plain", {"Allow": "POST, DELETE"})
        try:
            msg = self._body()
        except ApiError as e:
            return self._json(e.status, mcp._error(None, -32700, str(e)))
        sid = self.headers.get("Mcp-Session-Id")
        sessions = self.server.mcp_sessions
        initializing = isinstance(msg, dict) and msg.get("method") == "initialize"
        if sid and sid not in sessions and not initializing:
            return self._json(404, mcp._error(None, -32001, "unknown session; initialize again"))
        session = {} if initializing else sessions.get(sid, {})
        ctx = mcp.Ctx(self.server.store, self.server.cfg, agent=mcp.agent_label(session.get("agent", "agent")))
        try:
            with self.server.lock:
                out = mcp.handle(msg, ctx, session)
        except Exception:
            log.exception("unhandled error in mcp")
            out = mcp._error(msg.get("id") if isinstance(msg, dict) else None, -32603, "internal error")
        extra = {}
        if initializing and isinstance(out, dict) and "result" in out:
            sid = secrets.token_urlsafe(18)
            if len(sessions) >= 200:
                sessions.pop(next(iter(sessions)))
            sessions[sid] = session
            extra["Mcp-Session-Id"] = sid
        if out is None:
            return self._send(202, b"", "text/plain", extra)
        return self._send(200, json.dumps(out, default=str).encode(), "application/json", extra)

    def _dispatch(self) -> None:
        parts = urlsplit(self.path)
        path = parts.path.rstrip("/") or "/"
        if self.command in ("GET", "HEAD") and path in ("/", "/index.html"):
            html = importlib.resources.files("tieline").joinpath("web/index.html").read_bytes()
            return self._send(200, html, "text/html; charset=utf-8")
        if path == "/mcp":
            return self._mcp()
        if not path.startswith("/api/"):
            return self._json(404, {"error": "not found"})
        if not self._authorized():
            self._drain()  # so the client sees the 401 rather than a reset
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

        def num(raw: str, what: str) -> int:
            if not raw.isdigit():
                raise ApiError(404, f"no such {what}")
            return int(raw)

        def arg(name: str, default: str = "") -> str:
            return (q.get(name) or [default])[0]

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
            case "GET", ["me"]:
                return 200, {"me": store.get_self()}
            case "POST", ["me"]:
                return 200, {"me": service.set_me(store, self._body())}
            case "GET", ["voice"]:
                return 200, service.get_voice(store)
            case "POST", ["voice"]:
                return 200, service.set_voice(store, self._body())
            case "POST", ["voice", "preview"]:
                me = store.get_self()
                return 200, service.preview_voice(self._body(), me["name"] if me else "")
            case "POST", ["voice", "style"]:
                return 200, service.suggest_style(self._body())
            case "POST", ["import"]:
                b = self._body()
                if not isinstance(b.get("content"), str):
                    raise ApiError(400, "content (the file's text) is required")
                return 200, service.run_import(store, cfg, str(b.get("kind")), text=b["content"])
            case "GET", ["entities", eid, "dossier"]:
                return 200, service.dossier(store, cfg, entity_id(eid))
            case "POST", ["entities", eid, "tone"]:
                return 200, service.set_tone(store, service.resolve_entity(store, entity_id(eid)), self._body().get("tone"))
            case "GET", ["intro"]:
                return 200, service.intro_path(store, cfg, arg("to"), arg("from") or None)
            case "POST", ["outreach"]:
                b = self._body()
                return 200, service.draft_outreach(store, cfg, b.get("entity"), b.get("goal") or "", b.get("tone"))
            case "GET", ["watches"]:
                return 200, {"watches": store.list_watches(), "enabled": cfg.watch.enabled}
            case "POST", ["watches"]:
                return 201, service.add_watch(store, cfg, self._body())
            case "GET", ["watches", "suggest"]:
                return 200, {"suggestions": service.suggest_watches(store, entity_id(arg("entity")))}
            case "POST", ["watches", wid]:
                w = store.get_watch(num(wid, "watch"))
                if w is None:
                    raise ApiError(404, "no such watch")
                b = self._body()
                if "enabled" in b:
                    store.set_watch_enabled(w["id"], bool(b["enabled"]))
                if b.get("run"):
                    if self.server.watcher is None:
                        raise ApiError(409, "watchlists are off: set watch.enabled = true and restart")
                    store.mark_watch_due(w["id"])
                    self.server.watcher.wake()
                return 200, store.get_watch(w["id"])
            case "DELETE", ["watches", wid]:
                store.delete_watch(num(wid, "watch"))
                return 200, {"ok": True}
            case "GET", ["updates"]:
                return 200, {"updates": service.list_updates(store, arg("status", "pending"))}
            case "POST", ["updates", uid]:
                return 200, service.review_update(store, cfg, num(uid, "update"), str(self._body().get("action")))
            case "POST", ["scan"]:
                return 200, service.scan_page(store, self._body())
            case "GET", ["research"]:
                return 200, {"runs": service.list_research(store), "enabled": cfg.research.enabled,
                             "provider": cfg.research.provider}
            case "POST", ["research"]:
                return 201, service.start_research(store, cfg, self._body())
            case "POST", ["research", "page"]:
                return 200, service.research_add_page(store, cfg, self._body())
            case "GET", ["research", rid]:
                return 200, service.get_research(store, num(rid, "research run"))
            case "POST", ["research", rid, "page"]:
                return 200, service.research_page(store, cfg, num(rid, "research run"), self._body())
            case "POST", ["research", rid, "stop"]:
                return 200, service.stop_research(store, num(rid, "research run"))
            case "GET", ["agents"]:
                host = cfg.server.host if cfg.server.host not in ("0.0.0.0", "::") else "127.0.0.1"
                url = f"http://{host}:{self.server.server_address[1]}/mcp"
                return 200, {"mode": cfg.agents.mode, "include_sensitive": cfg.agents.include_sensitive,
                             "mcp_url": url, "tools": [t.name for t in mcp._tools_for(cfg)]}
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
