"""Operations shared by the HTTP API, the MCP tools and the CLI.

Everything that writes goes through prepare_capture, so redaction, the sensitive-category
policy and provenance apply the same way to the extension, imports and agents.
"""

from __future__ import annotations

import copy
import re
from datetime import datetime, timezone
from pathlib import Path

from . import imports as imp
from .config import Config
from .extract import extract_identifiers, redact_hard_identifiers, sensitive_categories, suggest_entities
from .imaging import ImageError, decode_data_url, strip_metadata
from .outreach import DEFAULT_VOICE, draft, infer_style, validate_voice
from .scoring import strongest_path, tie_strengths
from .store import KINDS, UPDATE_STATUSES, WATCH_KINDS, Store, normalize
from .watch import match_entities, news_feed_url

MAX_IMAGES = 20
SOURCE_KINDS_FOR_HOOK = ("selection", "page", "link", "image", "screenshot", "watch", "agent")
CONTACT_KINDS = ("meeting", "email", "agent")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def strengths(store: Store, cfg: Config, now: datetime | None = None) -> dict[tuple[int, int], float]:
    return tie_strengths(
        store.evidence(now=now or datetime.now(timezone.utc)),
        explicit_weight=cfg.scoring.explicit_weight,
        co_mention_weight=cfg.scoring.co_mention_weight,
        half_life_days=cfg.scoring.half_life_days,
    )


def _pair(a: int, b: int) -> tuple[int, int]:
    return (a, b) if repr(a) <= repr(b) else (b, a)


def build_graph(store: Store, cfg: Config, now: datetime | None = None) -> dict:
    st = strengths(store, cfg, now)
    types = store.relation_types()
    me = store.get_self()
    you = me["entity_id"] if me else None
    nodes = [{"id": e["id"], "name": e["name"], "kind": e["kind"], "mentions": e["mentions"],
              "photo_image_id": e["photo_image_id"], "is_you": e["id"] == you}
             for e in store.list_entities()]
    edges = [{"source": a, "target": b, "strength": round(s, 4),
              "types": sorted(types.get((min(a, b), max(a, b)), ()))}
             for (a, b), s in st.items()]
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


# ---- lookups ------------------------------------------------------------------------

def resolve_entity(store: Store, ref, kind: str | None = None) -> int:
    """An entity id from an id, a numeric string or a name (aliases count)."""
    if isinstance(ref, bool):
        ref = None
    if isinstance(ref, int) or isinstance(ref, str) and ref.strip().isdigit():
        eid = int(ref)
        if store.get_entity(eid) is None:
            raise ApiError(404, "no such entity")
        return eid
    if not isinstance(ref, str) or not ref.strip():
        raise ApiError(400, "name an entity by id or name")
    found = store.find_entity(ref, kind)
    if found is None:
        raise ApiError(404, "no entity by that name")
    return found


def _you(store: Store) -> int | None:
    me = store.get_self()
    return me["entity_id"] if me else None


def search(store: Store, cfg: Config, query: str = "", kind: str | None = None, limit: int = 20) -> list[dict]:
    if kind is not None and kind not in KINDS:
        raise ApiError(400, f"kind must be one of {', '.join(KINDS)}")
    q = normalize(query or "")
    st, you = strengths(store, cfg), _you(store)
    out = []
    for e in store.list_entities():
        if kind and e["kind"] != kind:
            continue
        if q and q not in normalize(e["name"]):
            continue
        out.append({"id": e["id"], "name": e["name"], "kind": e["kind"], "mentions": e["mentions"],
                    "strength_to_you": round(st.get(_pair(you, e["id"]), 0.0), 3) if you else None,
                    "is_you": e["id"] == you})
    out.sort(key=lambda r: (-(r["strength_to_you"] or 0), -r["mentions"], r["name"]))
    return out[:max(1, min(int(limit), 200))]


def _ties(st: dict, eid: int) -> dict[int, float]:
    out = {}
    for (a, b), s in st.items():
        if a == eid:
            out[b] = s
        elif b == eid:
            out[a] = s
    return out


def dossier(store: Store, cfg: Config, eid: int, *, for_agent: bool = False) -> dict:
    ent = store.get_entity(eid)
    if ent is None:
        raise ApiError(404, "no such entity")
    st, you = strengths(store, cfg), _you(store)
    types = store.relation_types()
    names = {e["id"]: e for e in store.list_entities()}
    ties = sorted(({"id": o, "name": names[o]["name"], "kind": names[o]["kind"], "strength": round(s, 3),
                    "types": sorted(types.get((min(o, eid), max(o, eid)), ()))}
                   for o, s in _ties(st, eid).items() if o in names), key=lambda t: -t["strength"])
    hide = for_agent and not cfg.agents.include_sensitive
    sources = [{"capture_id": m["id"], "date": m["captured_at"][:10], "kind": m["kind"], "url": m["url"],
                "title": m["title"], "excerpt": (m["text"] or m["note"])[:300], "tags": m["tags"],
                "sensitive": m["sensitive"]}
               for m in ent["mentions"] if not (hide and m["sensitive"])]
    contact = next((s for s in sources if s["kind"] in CONTACT_KINDS), None)
    return {
        "id": eid, "name": ent["name"], "kind": ent["kind"], "aliases": ent["aliases"], "tone": ent["tone"],
        "photo_image_id": ent["photo_image_id"], "is_you": eid == you,
        "strength_to_you": round(st.get(_pair(you, eid), 0.0), 3) if you and you != eid else None,
        "last_contact": {"date": contact["date"], "kind": contact["kind"], "title": contact["title"]} if contact else None,
        "ties": ties[:25], "sources": sources[:30], "hidden_sensitive_sources": len(ent["mentions"]) - len(sources),
        "watches": [{"id": w["id"], "kind": w["kind"], "label": w["label"], "target": w["target"]}
                    for w in store.list_watches() if w["entity_id"] == eid],
        "pending_updates": sum(1 for u in store.list_updates("pending") if any(x["id"] == eid for x in u["entities"])),
    }


def intro_path(store: Store, cfg: Config, to_ref, from_ref=None) -> dict:
    dst = resolve_entity(store, to_ref)
    if from_ref in (None, ""):
        src = _you(store)
        if src is None:
            raise ApiError(409, "tell Tieline who you are first (onboarding, or `tieline me \"Your Name\"`)")
    else:
        src = resolve_entity(store, from_ref)
    st = strengths(store, cfg)
    ids = strongest_path(st, src, dst)
    if not ids:
        return {"path": None, "assessment": "No route yet. Capture or log someone who connects to them."}
    names = {e["id"]: e for e in store.list_entities()}
    types = store.relation_types()
    hops = []
    for a, b in zip(ids, ids[1:]):
        hops.append({"from": names[a]["name"], "to": names[b]["name"], "strength": round(st[_pair(a, b)], 3),
                     "types": sorted(types.get((min(a, b), max(a, b)), ()))})
    path = [{"id": i, "name": names[i]["name"], "kind": names[i]["kind"]} for i in ids]
    if len(ids) == 2:
        verdict = "Direct tie. No introduction needed."
    else:
        weak = min(hops, key=lambda h: h["strength"])
        n = len(ids) - 2
        verdict = (f"{n} introduction{'s' if n != 1 else ''} away. Weakest link: {weak['from']} to {weak['to']}"
                   f" ({weak['strength']:.1f}).")
    return {"path": path, "hops": hops, "assessment": verdict}


# ---- you and your voice ---------------------------------------------------------------

def set_me(store: Store, body: dict) -> dict:
    name = body.get("name")
    emails = body.get("emails", None)
    if not isinstance(name, str) or not name.strip() or len(name) > 120:
        raise ApiError(400, "name is required (up to 120 characters)")
    if emails is not None and (not isinstance(emails, list) or len(emails) > 20 or not all(
            isinstance(e, str) and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", e.strip()) for e in emails)):
        raise ApiError(400, "emails must be a list of up to 20 email addresses")
    store.set_self(name, emails)
    return store.get_self()


def get_voice(store: Store) -> dict:
    saved = store.get_setting("voice")
    if saved is None:
        return copy.deepcopy(DEFAULT_VOICE)
    try:
        return validate_voice(saved)
    except ValueError:
        return copy.deepcopy(DEFAULT_VOICE)


def set_voice(store: Store, body: dict) -> dict:
    try:
        voice = validate_voice(body)
    except ValueError as e:
        raise ApiError(400, str(e)) from None
    store.set_setting("voice", voice)
    return voice


PREVIEW_CONTEXT = {"name": "Jordan Lee (example)", "first_name": "Jordan", "org": "Northwind Labs",
                   "hook": '"Northwind raises Series A"', "mutual": "Priya Shah", "strength_to_you": 0.0, "types": []}


def preview_voice(body: dict, my_name: str = "") -> dict:
    """Render every tone of an unsaved voice against a made-up recipient, so onboarding can show it."""
    if not isinstance(body, dict):
        raise ApiError(400, "body must be a JSON object")
    goal = body.get("goal") or ""
    if not isinstance(goal, str) or len(goal) > 1000:
        raise ApiError(400, "goal must be text under 1000 characters")
    try:
        voice = validate_voice(body.get("voice", {}))
    except ValueError as e:
        raise ApiError(400, str(e)) from None
    ctx = PREVIEW_CONTEXT | {"my_name": my_name or "Alex Morgan"}
    previews = {}
    for tone in voice["tones"]:
        d = draft(ctx, voice, tone=tone, goal=goal)
        previews[tone] = {"subject": d["subject"], "body": d["body"], "unknown_fields": d["unknown_fields"]}
    return {"sample": {"name": ctx["name"], "org": ctx["org"]}, "previews": previews}


def suggest_style(body: dict) -> dict:
    samples = body.get("samples")
    if not isinstance(samples, list) or not all(isinstance(s, str) for s in samples):
        raise ApiError(400, "samples must be a list of messages")
    return infer_style([s[:2000] for s in samples[:5]])


def outreach_context(store: Store, cfg: Config, eid: int) -> dict:
    ent = store.get_entity(eid)
    if ent is None:
        raise ApiError(404, "no such entity")
    me = store.get_self()
    you = me["entity_id"] if me else None
    st = strengths(store, cfg)
    names = {e["id"]: e for e in store.list_entities()}
    org = next((r["other"] for r in ent["relations"] if r["direction"] == "out" and r["other_kind"] == "org"
                and normalize(r["type"]).replace(" ", "_") in ("works_at", "founded", "employee_of", "member_of")), "")
    hook_cap = next((m for m in ent["mentions"] if m["kind"] in SOURCE_KINDS_FOR_HOOK and not m["sensitive"]
                     and m["title"]), None)
    mutual = ""
    if you and you != eid:
        mine, theirs = _ties(st, you), _ties(st, eid)
        shared = [(min(mine[o], theirs[o]), o) for o in set(mine) & set(theirs)
                  if o in names and names[o]["kind"] == "person" and o not in (you, eid)]
        if shared:
            mutual = names[max(shared)[1]]["name"]
    contact = next((m for m in ent["mentions"] if m["kind"] in CONTACT_KINDS), None)
    types = sorted({normalize(r["type"]).replace(" ", "_") for r in ent["relations"]})
    strength = st.get(_pair(you, eid), 0.0) if you and you != eid else 0.0
    ctx = {"name": ent["name"], "first_name": ent["name"].split()[0] if ent["kind"] == "person" else ent["name"],
           "org": org, "my_name": me["name"] if me else "", "hook": f'"{hook_cap["title"]}"' if hook_cap else "",
           "mutual": mutual, "strength_to_you": round(strength, 3), "types": types, "tone_override": ent["tone"]}
    facts = [f for f in (
        f"Works with {org}" if org else "",
        f"Tie strength to you: {strength:.1f}" if you else "You have not told Tieline who you are yet",
        f"Mutual connection: {mutual}" if mutual else "",
        f"Last contact: {contact['captured_at'][:10]} ({contact['kind']}: {contact['title']})" if contact else "",
        f"Recent source: {hook_cap['title']} ({hook_cap['url']})" if hook_cap else "",
    ) if f]
    return ctx | {"facts": facts}


def draft_outreach(store: Store, cfg: Config, ref, goal: str = "", tone: str | None = None) -> dict:
    eid = resolve_entity(store, ref)
    if not isinstance(goal, str) or len(goal) > 1000:
        raise ApiError(400, "goal must be text under 1000 characters")
    ctx = outreach_context(store, cfg, eid)
    voice = get_voice(store)
    try:
        d = draft(ctx, voice, tone=tone or None, goal=goal, close_strength=cfg.outreach.close_strength,
                  formal_relations=cfg.outreach.formal_relations)
    except ValueError as e:
        raise ApiError(400, str(e)) from None
    return d | {
        "to": {"id": eid, "name": ctx["name"]}, "facts": ctx["facts"], "tones": list(voice["tones"]),
        "voice_samples": voice["samples"],
        "agent_guidance": "Rewrite in the user's voice using voice_samples and the tone's style. Use only the facts"
                          " listed; do not invent shared history. Never send without the user's explicit approval.",
    }


def set_tone(store: Store, eid: int, tone) -> dict:
    voice = get_voice(store)
    if tone is not None and tone not in voice["tones"]:
        raise ApiError(400, f"tone must be one of {', '.join(voice['tones'])}, or null for automatic")
    store.set_entity_tone(eid, tone)
    return {"id": eid, "tone": tone}


# ---- imports ------------------------------------------------------------------------

def run_import(store: Store, cfg: Config, kind: str, *, text: str | None = None, path: Path | None = None,
               now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    if kind not in imp.KINDS:
        raise ApiError(400, f"import kind must be one of {', '.join(imp.KINDS)}")
    me = store.get_self()
    if me is None:
        raise ApiError(409, "tell Tieline who you are first (onboarding, or `tieline me \"Your Name\"`)")
    emails = set(me["emails"])
    info: dict = {}
    try:
        if kind == "linkedin":
            records = imp.parse_linkedin_csv(text or "")
        elif kind == "vcard":
            records = imp.parse_vcards(text or "")
        elif kind == "ics":
            records, info = imp.parse_ics(text or "", emails, cfg.imports.max_attendees, now, self_name=me["name"])
        else:
            if path is None:
                raise ApiError(400, "mail imports read an mbox file from disk: use `tieline import mail FILE`")
            records, info = imp.mail_records(path, emails)
    except (ValueError, UnicodeDecodeError) as e:
        raise ApiError(400, f"could not read that file: {e}") from None
    except OSError as e:
        raise ApiError(400, f"could not open that file: {e.strerror}") from None

    res = {"kind": kind, "records": len(records), "added": 0, "updated": 0, "skipped": 0, "blocked": 0,
           "expired": 0, "details": info}
    cutoff = cfg.privacy.retention_days
    for rec in records:
        when = rec["when"] or now
        if cutoff and (now - when).days > cutoff:
            res["expired"] += 1
            continue
        existing = store.capture_by_import_key(rec["key"])
        if existing is not None and not rec.get("replace"):
            res["skipped"] += 1
            continue
        people = [p for p in rec["people"] if normalize(p["name"]) != normalize(me["name"])]
        if not people:
            res["skipped"] += 1
            continue
        orgs = sorted({p["org"] for p in people if p.get("org")})
        payload = {
            "url": rec["url"], "title": rec["title"], "text": rec["text"], "kind": rec["kind"], "tags": rec["tags"],
            "entities": [{"name": me["name"], "kind": "person"}] + [{"name": p["name"], "kind": "person"} for p in people]
                        + [{"name": o, "kind": "org"} for o in orgs],
            "relations": [{"src": me["name"], "dst": p["name"], "type": rec["relation"]} for p in people]
                         + [{"src": p["name"], "dst": p["org"], "type": "works_at"} for p in people if p.get("org")],
        }
        try:
            kwargs = prepare_capture(payload, cfg)
        except ApiError as e:
            if e.status == 422:
                res["blocked"] += 1
                continue
            raise
        if existing is not None:
            store.delete_captures([existing])
            res["updated"] += 1
        else:
            res["added"] += 1
        store.add_capture(**kwargs, captured_at=when, import_key=rec["key"])
    return res


# ---- watches and updates -----------------------------------------------------------------

def add_watch(store: Store, cfg: Config, body: dict) -> dict:
    kind = body.get("kind")
    target = body.get("target")
    if kind not in WATCH_KINDS:
        raise ApiError(400, f"kind must be one of {', '.join(WATCH_KINDS)}")
    if not isinstance(target, str) or not target.strip() or len(target) > 2000:
        raise ApiError(400, "target is required: a feed or page URL, or a CIK for edgar")
    target = target.strip()
    if kind == "edgar":
        if not re.fullmatch(r"\d{1,10}", target):
            raise ApiError(400, "an edgar watch needs the company's numeric CIK")
    elif not re.match(r"https?://", target):
        raise ApiError(400, "target must be an http(s) URL")
    if len(store.list_watches()) >= cfg.watch.max_watches:
        raise ApiError(409, f"at most {cfg.watch.max_watches} watches (watch.max_watches)")
    about = body.get("about")
    eid = resolve_entity(store, about) if about not in (None, "") else None
    interval = body.get("interval_hours", cfg.watch.default_interval_hours)
    if not isinstance(interval, int) or isinstance(interval, bool) or interval < cfg.watch.min_interval_hours:
        raise ApiError(400, f"interval_hours must be a whole number >= {cfg.watch.min_interval_hours}")
    label = str(body.get("label") or "")[:120]
    wid = store.add_watch(kind=kind, target=target, label=label, entity_id=eid, interval_hours=interval)
    return {"id": wid, "enabled_globally": cfg.watch.enabled}


def suggest_watches(store: Store, eid: int) -> list[dict]:
    ent = store.get_entity(eid)
    if ent is None:
        raise ApiError(404, "no such entity")
    return [{"kind": "rss", "target": news_feed_url(ent["name"]), "label": f"News: {ent['name']}",
             "note": "Google News search feed. Check the results look right before relying on it."}]


def review_update(store: Store, cfg: Config, update_id: int, action: str) -> dict:
    u = store.get_update(update_id)
    if u is None:
        raise ApiError(404, "no such update")
    if action == "dismiss":
        store.set_update_status(update_id, "dismissed")
        return {"id": update_id, "status": "dismissed"}
    if action != "accept":
        raise ApiError(400, "action must be accept or dismiss")
    if u["status"] == "accepted":
        return {"id": update_id, "status": "accepted", "capture_id": u["capture_id"]}
    payload = {"url": u["url"], "title": u["title"], "text": u["summary"], "kind": "watch", "tags": ["watch"],
               "entities": [{"name": e["name"], "kind": e["kind"]} for e in u["entities"]]}
    kwargs = prepare_capture(payload, cfg)
    found = datetime.fromisoformat(u["found_at"])
    cap = store.add_capture(**kwargs, captured_at=found)
    store.set_update_status(update_id, "accepted", cap["id"])
    return {"id": update_id, "status": "accepted", "capture_id": cap["id"]}


def list_updates(store: Store, status: str = "pending", limit: int = 100) -> list[dict]:
    if status not in UPDATE_STATUSES:
        raise ApiError(400, f"status must be one of {', '.join(UPDATE_STATUSES)}")
    return store.list_updates(status, max(1, min(int(limit), 500)))


# ---- agents ---------------------------------------------------------------------------

def _agent_tag(agent: str) -> str:
    return re.sub(r"[^a-z0-9._-]+", "-", (agent or "agent").lower()).strip("-")[:40] or "agent"


def log_interaction(store: Store, cfg: Config, agent: str, args: dict) -> dict:
    """An agent records something that happened, on your behalf. Provenance names the agent."""
    person, note = args.get("person"), args.get("note", "")
    if not isinstance(person, str) or not person.strip():
        raise ApiError(400, "person is required")
    if not isinstance(note, str) or len(note) > 5000:
        raise ApiError(400, "note must be text under 5000 characters")
    org, relation = args.get("org") or "", args.get("relation") or "works_at"
    if not isinstance(org, str) or not isinstance(relation, str):
        raise ApiError(400, "org and relation must be text")
    when = None
    if args.get("when"):
        try:
            when = datetime.fromisoformat(str(args["when"]))
        except ValueError:
            raise ApiError(400, "when must be an ISO date such as 2026-12-01") from None
        when = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
        if when > datetime.now(timezone.utc):
            raise ApiError(400, "when cannot be in the future")
    tag = _agent_tag(agent)
    me = store.get_self()
    entities = [{"name": person.strip(), "kind": "person"}]
    relations = []
    if org.strip():
        entities.append({"name": org.strip(), "kind": "org"})
        relations.append({"src": person.strip(), "dst": org.strip(), "type": relation.strip()[:60]})
    if me and args.get("met", True) and normalize(me["name"]) != normalize(person):
        entities.append({"name": me["name"], "kind": "person"})
        relations.append({"src": me["name"], "dst": person.strip(), "type": "met"})
    payload = {"url": str(args.get("url") or f"agent:{tag}")[:2000], "title": f"Logged by {tag}: {person.strip()}",
               "text": note, "kind": "agent", "tags": ["agent", tag], "entities": entities, "relations": relations}
    kwargs = prepare_capture(payload, cfg)
    cap = store.add_capture(**kwargs, captured_at=when)
    return {"capture_id": cap["id"], "entity_ids": cap["entity_ids"], "sensitive": kwargs["sensitive"]}


# ---- page scan (extension) ----------------------------------------------------------------

def scan_page(store: Store, payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ApiError(400, "body must be a JSON object")
    text = redact_hard_identifiers(str(payload.get("text") or "")[:50_000])
    structured = payload.get("structured") or []
    if not isinstance(structured, list):
        raise ApiError(400, "structured must be a list")
    seen, found = set(), []
    for item in structured[:100]:
        if not isinstance(item, dict) or item.get("type") not in ("person", "org"):
            continue
        name = re.sub(r"\s+", " ", str(item.get("name") or "")).strip()[:120]
        if not normalize(name) or (item["type"], normalize(name)) in seen:
            continue
        seen.add((item["type"], normalize(name)))
        links = [u for u in item.get("sameAs") or [] if isinstance(u, str) and re.match(r"https?://", u)][:5]
        found.append({"name": name, "kind": item["type"], "role": str(item.get("jobTitle") or "")[:120],
                      "org": re.sub(r"\s+", " ", str(item.get("worksFor") or "")).strip()[:120], "links": links,
                      "known_id": store.find_entity(name, item["type"])})
    suggestions = [s | {"known_id": store.find_entity(s["name"], s["kind"])} for s in suggest_entities(text)
                   if (s["kind"], normalize(s["name"])) not in seen]
    ents = store.entities_for_matching()
    known_ids = set(match_entities(text, ents))
    known = [{"id": e["id"], "name": e["name"], "kind": e["kind"]} for e in ents if e["id"] in known_ids]
    return {"structured": found, "suggestions": suggestions, "known": known,
            "sensitive": sorted(sensitive_categories(text))}
