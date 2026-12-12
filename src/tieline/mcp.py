"""Model Context Protocol server: Tieline as a tool for your agents (Hermes, Claude, others).

Served by `tieline serve` at POST /mcp (Streamable HTTP, JSON responses, bearer token), and over
stdio by `tieline mcp`, a bridge that forwards each message to that endpoint. Tools call the same
service layer as the UI, so redaction, the sensitive policy and provenance apply. With
agents.mode = "read" every tool that changes data is hidden and refused.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable

from . import service as svc

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "tieline", "title": "Tieline social intelligence", "version": "0.3.0"}
INSTRUCTIONS = (
    "Tieline is the user's private map of the people and organisations in their working life. Every fact "
    "carries its source. Use tieline_search and tieline_dossier before writing to or about someone, "
    "tieline_intro_path to find a warm introduction, and tieline_draft_outreach for a first draft in the user's "
    "voice. Do not invent shared history, and never send a message without the user's explicit approval. "
    "Log real interactions with tieline_log_interaction so the map stays current. When you research someone "
    "on the web, record each professional fact with tieline_propose_finding and its source URL; the user "
    "reviews it in Updates. Do not look for or record where anyone lives, their family, age or other "
    "personal matters: Tieline refuses those."
)


@dataclass
class Tool:
    name: str
    description: str
    schema: dict
    run: Callable[[Any, dict], Any]
    writes: bool = False
    title: str = ""


def _s(**props) -> dict:
    req = [k for k, v in props.items() if v.pop("required", False)]
    return {"type": "object", "properties": props, "required": req, "additionalProperties": False}


def _str(desc: str, required: bool = False, enum=None) -> dict:
    d = {"type": "string", "description": desc, "required": required}
    if enum:
        d["enum"] = list(enum)
    return d


def _int(desc: str, required: bool = False) -> dict:
    return {"type": "integer", "description": desc, "required": required}


def _list(desc: str, item: dict) -> dict:
    return {"type": "array", "description": desc, "items": item, "required": False}


_ENTITY = {"type": "object", "properties": {"name": {"type": "string"},
                                            "kind": {"type": "string", "enum": ["person", "org", "place", "topic"]}},
           "required": ["name", "kind"], "additionalProperties": False}
_RELATION = {"type": "object", "properties": {"src": {"type": "string"}, "dst": {"type": "string"},
                                              "type": {"type": "string", "enum": list(svc.rs.RELATION_TYPES)}},
             "required": ["src", "dst", "type"], "additionalProperties": False}


TOOLS = [
    Tool("tieline_search", "Find people and organisations on the user's map by name. Returns ids, kinds, mention "
         "counts and tie strength to the user (higher is closer).",
         _s(query=_str("Name or part of a name; empty lists the strongest ties"),
            kind=_str("Filter by kind", enum=("person", "org", "place", "topic")), limit=_int("Max results, default 20")),
         lambda c, a: {"results": svc.search(c.store, c.cfg, a.get("query", ""), a.get("kind"), a.get("limit", 20))},
         title="Search the map"),
    Tool("tieline_dossier", "Everything the user knows about one person or organisation: ties with strengths and "
         "relation types, last contact, watches, and dated sources with URLs.",
         _s(entity=_str("Entity id or exact name", required=True)),
         lambda c, a: svc.dossier(c.store, c.cfg, svc.resolve_entity(c.store, a.get("entity")), for_agent=True),
         title="Read a dossier"),
    Tool("tieline_intro_path", "The warmest chain of introductions to someone: strongest, most recent ties win. "
         "Starts from the user unless 'from' is given.",
         _s(to=_str("Target entity id or name", required=True), **{"from": _str("Start entity; default: the user")}),
         lambda c, a: svc.intro_path(c.store, c.cfg, a.get("to"), a.get("from")), title="Find a warm intro"),
    Tool("tieline_draft_outreach", "A first-draft message to someone in the user's own voice. The tone is chosen "
         "from the relationship (close ties get the user's casual style). Returns the draft, the facts it may use, "
         "the user's sample messages and guidance for rewriting. Nothing is sent.",
         _s(entity=_str("Who to write to: id or name", required=True),
            goal=_str("What the user wants from the message, in a sentence"),
            tone=_str("Force a tone by name; default picks one from the relationship")),
         lambda c, a: svc.draft_outreach(c.store, c.cfg, a.get("entity"), a.get("goal", ""), a.get("tone")),
         title="Draft outreach"),
    Tool("tieline_voice", "The user's writing voice: tones with templates and style rules, and sample messages.",
         _s(), lambda c, a: svc.get_voice(c.store), title="Read the user's voice"),
    Tool("tieline_updates", "Findings from the user's watchlists waiting for review (or already reviewed).",
         _s(status=_str("Which updates", enum=("pending", "accepted", "dismissed")), limit=_int("Max results")),
         lambda c, a: {"updates": svc.list_updates(c.store, a.get("status", "pending"), a.get("limit", 50))},
         title="List watch updates"),
    Tool("tieline_log_interaction", "Record something that really happened (a call, meeting, intro, new role) so "
         "the map stays current. Stored with this agent named as the source.",
         _s(person=_str("Full name of the person", required=True), note=_str("What happened, in a sentence or two"),
            org=_str("Their organisation, if relevant"), relation=_str("Their link to org, default works_at"),
            when=_str("ISO date it happened; default now"), url=_str("Source URL, if there is one"),
            met={"type": "boolean", "description": "Whether the user was there (adds a 'met' tie); default true"}),
         lambda c, a: svc.log_interaction(c.store, c.cfg, c.agent, a), writes=True, title="Log an interaction"),
    Tool("tieline_review_update", "Accept a watchlist finding into the map (it becomes a sourced capture) or "
         "dismiss it. Only accept findings the user would agree are about the right person.",
         _s(id=_int("Update id", required=True), action=_str("accept or dismiss", required=True, enum=("accept", "dismiss"))),
         lambda c, a: svc.review_update(c.store, c.cfg, int(a.get("id", 0)), a.get("action", "")), writes=True,
         title="Review an update"),
    Tool("tieline_add_watch", "Watch one source for news about the user's contacts: an RSS/Atom feed, a web page, "
         "or a company's SEC filings (edgar, by CIK). Findings arrive as updates for review. Runs only when the user "
         "has turned watchlists on.",
         _s(kind=_str("Source type", required=True, enum=("rss", "page", "edgar")),
            target=_str("Feed or page URL, or numeric CIK", required=True),
            about=_str("Entity this watch is about (id or name), optional"), label=_str("Short label"),
            interval_hours=_int("How often to check")),
         lambda c, a: svc.add_watch(c.store, c.cfg, a), writes=True, title="Add a watch"),
    Tool("tieline_propose_finding", "Propose one professional fact you found on the web about someone, with the "
         "page that states it. It goes to the user's Updates for review, not straight onto the map. Allowed: roles, "
         "employers, public offices, boards, memberships, education, work connections, and where an organisation is "
         "(located_in links an org to a place). Refused: homes or where anyone lives, family, age, health, religion, "
         "politics, sexuality, criminal matters, personal accounts, contact details, and people-search sites.",
         _s(subject=_str("Full name of the person or organisation this is about", required=True),
            claim=_str("The fact, in one sentence", required=True),
            url=_str("The page that states it", required=True),
            quote=_str("Words copied from that page that support the claim"),
            category=_str("Kind of fact", enum=svc.rs.CATEGORIES),
            subject_kind=_str("person (default) or org", enum=("person", "org")),
            entities=_list("People, organisations and places in the fact", _ENTITY),
            relations=_list("Links between those entities", _RELATION)),
         lambda c, a: svc.propose_finding(c.store, c.cfg, c.agent, a), writes=True, title="Propose a finding"),
    Tool("tieline_research_runs", "Recent research runs the user started from the browser extension, with status "
         "and how many findings each produced.", _s(),
         lambda c, a: {"runs": svc.list_research(c.store)}, title="List research runs"),
]
_REQUIRED_INT = {"tieline_review_update": ("id",)}


@dataclass
class Ctx:
    store: Any
    cfg: Any
    agent: str = "agent"


def _tools_for(cfg) -> list[Tool]:
    return [t for t in TOOLS if cfg.agents.mode == "write" or not t.writes]


def _tool_json(t: Tool) -> dict:
    return {"name": t.name, "title": t.title, "description": t.description, "inputSchema": t.schema,
            "annotations": {"readOnlyHint": not t.writes, "destructiveHint": False, "openWorldHint": False}}


def _error(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def _check_args(t: Tool, args: dict) -> str | None:
    props = t.schema["properties"]
    for k in t.schema["required"]:
        if args.get(k) in (None, ""):
            return f"missing required argument {k!r}"
    for k in _REQUIRED_INT.get(t.name, ()):
        if not isinstance(args.get(k), int) or isinstance(args.get(k), bool):
            return f"{k} must be an integer"
    for k, v in args.items():
        if k not in props:
            return f"unknown argument {k!r}"
        want = props[k]["type"]
        ok = {"string": isinstance(v, str), "integer": isinstance(v, int) and not isinstance(v, bool),
              "boolean": isinstance(v, bool), "array": isinstance(v, list) and all(isinstance(x, dict) for x in v)}[want]
        if not ok:
            return f"{k} must be a {want}"
        if "enum" in props[k] and v not in props[k]["enum"]:
            return f"{k} must be one of {', '.join(props[k]['enum'])}"
    return None


def handle(msg: Any, ctx: Ctx, session: dict | None = None) -> dict | list | None:
    """One JSON-RPC message (or a batch) in, response(s) out. Notifications return None."""
    if isinstance(msg, list):
        out = [r for r in (handle(m, ctx, session) for m in msg) if r is not None]
        return out or None
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request")
    mid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
    if "id" not in msg:
        return None  # notification (initialized, cancelled, ...)
    if method == "initialize":
        want = params.get("protocolVersion")
        version = want if want in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
        if session is not None:
            info = params.get("clientInfo") or {}
            session["agent"] = str(info.get("name") or "agent")
            session["version"] = version
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [_tool_json(t) for t in _tools_for(ctx.cfg)]}}
    if method in ("resources/list", "prompts/list"):
        return {"jsonrpc": "2.0", "id": mid, "result": {method.split("/")[0]: []}}
    if method != "tools/call":
        return _error(mid, -32601, f"method not found: {method}")

    name, args = params.get("name"), params.get("arguments") or {}
    tool = next((t for t in TOOLS if t.name == name), None)
    if tool is None or not isinstance(args, dict):
        return _error(mid, -32602, f"unknown tool: {name}")
    if tool.writes and ctx.cfg.agents.mode != "write":
        return _result(mid, "Tieline is in read-only mode for agents (agents.mode = \"read\").", error=True)
    problem = _check_args(tool, args)
    if problem:
        return _result(mid, problem, error=True)
    try:
        value = tool.run(ctx, args)
    except svc.ApiError as e:
        return _result(mid, str(e), error=True)
    except ValueError as e:
        return _result(mid, str(e), error=True)
    return _result(mid, value, version=(session or {}).get("version"))


def _result(mid, value, error: bool = False, version: str | None = None) -> dict:
    text = value if isinstance(value, str) else json.dumps(value, default=str, ensure_ascii=False)
    res: dict = {"content": [{"type": "text", "text": text}], "isError": error}
    if not error and isinstance(value, dict) and (version or SUPPORTED_VERSIONS[0]) >= "2025-06-18":
        res["structuredContent"] = json.loads(json.dumps(value, default=str))
    return {"jsonrpc": "2.0", "id": mid, "result": res}


def agent_label(raw: str) -> str:
    return re.sub(r"[^\w .-]+", "", raw)[:60] or "agent"
