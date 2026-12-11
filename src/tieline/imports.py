"""Importers for data you already own: LinkedIn connections, contacts, calendars, mail headers.

Each parser is pure and returns records:
    {key, kind, url, title, text, when, tags, relation, people: [{name, org?, role?}]}
`relation` is how you relate to each person ("knows", "met", "emails"). The service layer turns
records into captures, so redaction and the sensitive-category policy still apply. Mail bodies
and subjects are never read: only From/To/Cc/Date headers.
"""

from __future__ import annotations

import csv
import email.utils
import io
import mailbox
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

KINDS = ("linkedin", "vcard", "ics", "mail")
_NOREPLY = re.compile(r"(no-?reply|do-?not-?reply|notifications?|mailer-daemon|bounce|newsletter|news|info|support)",
                      re.I)


def name_from_email(addr: str) -> str | None:
    """jane.doe@x -> Jane Doe. None when the local part does not look like a name."""
    local = addr.split("@", 1)[0]
    if _NOREPLY.fullmatch(local) or "-" in local and _NOREPLY.search(local):
        return None
    parts = [p for p in re.split(r"[._]", local) if p]
    if len(parts) < 2 or not all(p.isalpha() and len(p) > 1 for p in parts):
        return None
    return " ".join(p.capitalize() for p in parts)


def _clean_name(cn: str) -> str:
    cn = re.sub(r"\s+", " ", cn.strip().strip('"')).strip()
    if cn.count(",") == 1:  # "Doe, Jane" -> "Jane Doe"
        last, first = (x.strip() for x in cn.split(","))
        if last and first:
            cn = f"{first} {last}"
    return cn


# ---- LinkedIn ---------------------------------------------------------------

def _linkedin_date(raw: str) -> datetime | None:
    for fmt in ("%d %b %Y", "%m/%d/%y", "%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw.strip(), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def parse_linkedin_csv(text: str) -> list[dict]:
    """LinkedIn's "Get a copy of your data" Connections.csv (it starts with a Notes preamble)."""
    lines = text.lstrip("﻿").splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("First Name,")), None)
    if start is None:
        raise ValueError("not a LinkedIn Connections.csv: no 'First Name,Last Name,...' header row")
    out = []
    for row in csv.DictReader(io.StringIO("\n".join(lines[start:]))):
        name = " ".join(x for x in ((row.get("First Name") or "").strip(), (row.get("Last Name") or "").strip()) if x)
        if not name:
            continue
        url = (row.get("URL") or "").strip()
        org, role = (row.get("Company") or "").strip(), (row.get("Position") or "").strip()
        mail = (row.get("Email Address") or "").strip()
        person = {"name": name, **({"org": org} if org else {}), **({"role": role} if role else {})}
        text_lines = [f"{role} at {org}" if role and org else role or org, f"Email: {mail}" if mail else ""]
        out.append({
            "key": f"linkedin:{url or name.casefold()}", "kind": "import", "url": url or "import:linkedin",
            "title": f"LinkedIn connection: {name}", "text": "\n".join(x for x in text_lines if x),
            "when": _linkedin_date(row.get("Connected On") or ""), "tags": ["import", "linkedin"],
            "relation": "knows", "people": [person],
        })
    return out


# ---- vCard / iCalendar shared line handling ----------------------------------

def _unfold(text: str) -> list[str]:
    out: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        elif line:
            out.append(line)
    return out


def _prop(line: str) -> tuple[str, dict[str, str], str]:
    """NAME;P1=a;P2="b, c":value -> ("NAME", {"P1": "a", "P2": "b, c"}, "value")."""
    head, quoted, i = "", False, 0
    for i, ch in enumerate(line):
        if ch == '"':
            quoted = not quoted
        elif ch == ":" and not quoted:
            break
    head, value = line[:i], line[i + 1:]
    parts = re.findall(r'(?:[^;"]|"[^"]*")+', head)
    params = {}
    for p in parts[1:]:
        k, _, v = p.partition("=")
        params[k.upper()] = v.strip('"')
    return (parts[0].upper() if parts else ""), params, value


def _unescape(v: str) -> str:
    return re.sub(r"\\([\\,;nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v)


def _blocks(lines: list[str], kind: str):
    cur = None
    for line in lines:
        name, params, value = _prop(line)
        if name == "BEGIN" and value.upper() == kind:
            cur = []
        elif name == "END" and value.upper() == kind and cur is not None:
            yield cur
            cur = None
        elif cur is not None:
            cur.append((name, params, value))


# ---- vCard -------------------------------------------------------------------

def parse_vcards(text: str) -> list[dict]:
    out = []
    for props in _blocks(_unfold(text), "VCARD"):
        get = lambda n: next((_unescape(v) for k, _, v in props if k == n), "")  # noqa: E731
        name = get("FN").strip()
        if not name and get("N"):
            last, first = (get("N").split(";") + ["", ""])[:2]
            name = " ".join(x for x in (first.strip(), last.strip()) if x)
        if not name:
            continue
        org = get("ORG").split(";")[0].strip()
        role = get("TITLE").strip()
        mails = [v.strip() for k, _, v in props if k == "EMAIL"]
        note = get("NOTE").strip()
        person = {"name": name, **({"org": org} if org else {}), **({"role": role} if role else {})}
        lines = [f"{role} at {org}" if role and org else role or org,
                 *(f"Email: {m}" for m in mails), f"Note: {note}" if note else ""]
        uid = get("UID").strip() or f"{name.casefold()}|{mails[0].lower() if mails else ''}"
        out.append({
            "key": f"vcard:{uid}", "kind": "import", "url": "import:contacts", "title": f"Contact: {name}",
            "text": "\n".join(x for x in lines if x), "when": None, "tags": ["import", "contacts"],
            "relation": "knows", "people": [person],
        })
    return out


# ---- iCalendar ---------------------------------------------------------------

def _ics_time(value: str, params: dict[str, str]) -> datetime | None:
    value = value.strip()
    try:
        if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
            return datetime.strptime(value[:8], "%Y%m%d").replace(tzinfo=timezone.utc)
        if value.endswith("Z"):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        local = datetime.strptime(value, "%Y%m%dT%H%M%S")
    except ValueError:
        return None
    tz = timezone.utc
    if params.get("TZID") and ZoneInfo is not None:
        try:
            tz = ZoneInfo(params["TZID"])
        except Exception:  # unknown zone or no tzdata (some Windows installs)
            tz = timezone.utc
    return local.replace(tzinfo=tz).astimezone(timezone.utc)


def parse_ics(text: str, self_emails: set[str], max_attendees: int, now: datetime,
              self_name: str | None = None) -> tuple[list[dict], dict]:
    """Past meetings with at least one other person. Big events are skipped as noise."""
    stats = {"future": 0, "cancelled": 0, "no_attendees": 0, "too_large": 0, "unnamed": 0}
    out = []
    mine = {e.lower() for e in self_emails}
    for props in _blocks(_unfold(text), "VEVENT"):
        get = lambda n: next(((v, p) for k, p, v in props if k == n), ("", {}))  # noqa: E731
        if get("STATUS")[0].strip().upper() == "CANCELLED":
            stats["cancelled"] += 1
            continue
        when = _ics_time(*get("DTSTART"))
        if when is None:
            continue
        if when > now:
            stats["future"] += 1
            continue
        people, seen = [], set()
        for k, p, v in props:
            if k not in ("ATTENDEE", "ORGANIZER"):
                continue
            addr = re.sub(r"^mailto:", "", v.strip(), flags=re.I).lower()
            if addr in mine or addr in seen:
                continue
            seen.add(addr)
            name = _clean_name(p.get("CN", "")) if p.get("CN") and "@" not in p.get("CN", "") else None
            name = name or name_from_email(addr)
            if not name:
                stats["unnamed"] += 1
                continue
            if self_name and name.casefold() == self_name.casefold():
                continue
            people.append({"name": name})
        if not seen:
            stats["no_attendees"] += 1
            continue
        if len(seen) > max_attendees:
            stats["too_large"] += 1
            continue
        if not people:
            continue
        uid = get("UID")[0].strip() or get("SUMMARY")[0]
        summary = _unescape(get("SUMMARY")[0]).strip() or "Meeting"
        out.append({
            "key": f"ics:{uid}:{when.isoformat()}", "kind": "meeting", "url": "import:calendar", "title": summary,
            "text": f"Meeting: {summary}\nWith: {', '.join(p['name'] for p in people)}", "when": when,
            "tags": ["import", "calendar"], "relation": "met", "people": people,
        })
    return out, stats


# ---- mail headers ------------------------------------------------------------

def mail_records(path: Path, self_emails: set[str]) -> tuple[list[dict], dict]:
    """One record per person you have written to, from an mbox export (Gmail Takeout etc.)."""
    box = mailbox.mbox(str(path), create=False)
    headers = []
    try:
        for msg in box:
            frm = email.utils.getaddresses(msg.get_all("From", []))
            rcpt = email.utils.getaddresses(msg.get_all("To", []) + msg.get_all("Cc", []))
            try:
                when = email.utils.parsedate_to_datetime(msg.get("Date", ""))
            except (TypeError, ValueError):
                when = None
            if when is not None and when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            headers.append((frm, rcpt, when))
    finally:
        box.close()

    mine = {e.lower() for e in self_emails}
    if not mine:
        counts = Counter(a.lower() for frm, _, _ in headers for _, a in frm if a)
        if counts:
            mine = {counts.most_common(1)[0][0]}

    people: dict[str, dict] = {}

    def touch(addr: str, display: str, when, field: str) -> None:
        addr = addr.lower()
        if not addr or addr in mine:
            return
        p = people.setdefault(addr, {"sent": 0, "received": 0, "last": None, "name": ""})
        p[field] += 1
        if display and "@" not in display:
            p["name"] = p["name"] or _clean_name(display)
        if when and (p["last"] is None or when > p["last"]):
            p["last"] = when

    for frm, rcpt, when in headers:
        from_me = any(a.lower() in mine for _, a in frm)
        if from_me:
            for display, addr in rcpt:
                touch(addr, display, when, "sent")
        else:
            for display, addr in frm:
                touch(addr, display, when, "received")

    out, unnamed = [], 0
    for addr, p in sorted(people.items()):
        if p["sent"] == 0:
            continue  # never wrote to them: newsletters, receipts, cold inbound
        name = p["name"] or name_from_email(addr)
        if not name:
            unnamed += 1
            continue
        last = p["last"].astimezone(timezone.utc) if p["last"] else None
        out.append({
            "key": f"mail:{addr}", "kind": "email", "url": "import:mail", "title": f"Email with {name}",
            "text": f"{p['sent']} sent, {p['received']} received."
                    + (f" Last message {last.date().isoformat()}." if last else "") + f"\nEmail: {addr}",
            "when": last, "tags": ["import", "mail"], "relation": "emails", "people": [{"name": name}],
            "replace": True,
        })
    return out, {"self_emails": sorted(mine), "messages": len(headers), "unnamed": unnamed}
