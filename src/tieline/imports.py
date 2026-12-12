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
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

KINDS = ("linkedin", "linkedin_messages", "linkedin_invitations", "vcard", "ics", "mail")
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


def _csv_from(text: str, first_col: str, what: str) -> csv.DictReader:
    lines = text.lstrip("\ufeff").splitlines()
    start = next((i for i, line in enumerate(lines) if line.casefold().startswith(first_col.casefold() + ",")), None)
    if start is None:
        raise ValueError(f"not a LinkedIn {what}: no '{first_col},...' header row")
    reader = csv.DictReader(io.StringIO("\n".join(lines[start:])))
    reader.fieldnames = [f.strip().upper() for f in reader.fieldnames or []]
    return reader


def _same(a: str, b: str) -> bool:
    return re.sub(r"\s+", " ", a).strip().casefold() == re.sub(r"\s+", " ", b).strip().casefold()


def parse_linkedin_messages(text: str, self_name: str) -> tuple[list[dict], dict]:
    """messages.csv from LinkedIn's full data export. Who and when only: CONTENT and SUBJECT are never read."""
    rows = list(_csv_from(text, "CONVERSATION ID", "messages.csv"))
    senders = Counter((r.get("FROM") or "").strip() for r in rows if (r.get("FROM") or "").strip())
    me = self_name if any(_same(f, self_name) for f in senders) else (senders.most_common(1)[0][0] if senders else "")
    people: dict[str, dict] = {}

    def touch(name: str, url: str, when, field: str) -> None:
        name = _clean_name(name)
        if not name or _same(name, me):
            return
        key = url or name.casefold()
        p = people.setdefault(key, {"name": name, "url": url, "sent": 0, "received": 0, "last": None})
        p[field] += 1
        if when and (p["last"] is None or when > p["last"]):
            p["last"] = when

    for r in rows:
        when = None
        raw = (r.get("DATE") or "").strip().removesuffix(" UTC")
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                when = datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
                break
            except ValueError:
                continue
        frm = (r.get("FROM") or "").strip()
        if _same(frm, me):
            names = [n for n in (r.get("TO") or "").split(",") if n.strip()]
            urls = [u.strip() for u in (r.get("RECIPIENT PROFILE URLS") or "").split(",") if u.strip()]
            for i, name in enumerate(names):
                touch(name, urls[i] if len(urls) == len(names) else "", when, "sent")
        else:
            touch(frm, (r.get("SENDER PROFILE URL") or "").strip(), when, "received")

    out = []
    for key, p in sorted(people.items()):
        if p["sent"] == 0:
            continue  # never wrote to them: recruiters, sales pitches, cold inbound
        last = p["last"]
        out.append({
            "key": f"linkedin-messages:{key}", "kind": "email", "url": p["url"] or "import:linkedin_messages",
            "title": f"LinkedIn messages with {p['name']}",
            "text": f"{p['sent']} sent, {p['received']} received." + (f" Last message {last.date().isoformat()}." if last else ""),
            "when": last, "tags": ["import", "linkedin"], "relation": "messages", "people": [{"name": p["name"]}],
            "replace": True,
        })
    return out, {"messages": len(rows), "conversations": len({r.get("CONVERSATION ID") for r in rows})}


def parse_linkedin_invitations(text: str, self_name: str) -> list[dict]:
    """Invitations.csv: who invited whom and when. The invitation note is never read."""
    out = []
    for r in _csv_from(text, "From", "Invitations.csv"):
        outgoing = (r.get("DIRECTION") or "").strip().upper() == "OUTGOING"
        name = _clean_name(r.get("TO" if outgoing else "FROM") or "")
        url = (r.get("INVITEEPROFILEURL" if outgoing else "INVITERPROFILEURL") or "").strip()
        if not name or _same(name, self_name):
            continue
        when = None
        for fmt in ("%m/%d/%y, %I:%M %p", "%m/%d/%Y, %I:%M %p", "%Y-%m-%d %H:%M:%S", "%m/%d/%y"):
            try:
                when = datetime.strptime((r.get("SENT AT") or "").strip(), fmt).replace(tzinfo=timezone.utc)
                break
            except ValueError:
                continue
        on = f" on {when.date().isoformat()}" if when else ""
        out.append({
            "key": f"linkedin-invite:{url or name.casefold()}:{'out' if outgoing else 'in'}", "kind": "import",
            "url": url or "import:linkedin_invitations", "title": f"LinkedIn invitation: {name}",
            "text": f"You invited {name} to connect{on}." if outgoing else f"{name} invited you to connect{on}.",
            "when": when, "tags": ["import", "linkedin"], "relation": "linkedin_invite", "people": [{"name": name}],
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

_WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


def _offset(text: str) -> timedelta | None:
    m = re.fullmatch(r"([+-])(\d{2})(\d{2})(\d{2})?", text.strip())
    if not m:
        return None
    delta = timedelta(hours=int(m[2]), minutes=int(m[3]), seconds=int(m[4] or 0))
    return delta if m[1] == "+" else -delta


def _vtimezones(lines: list[str]) -> dict[str, list[dict]]:
    """TZID -> its STANDARD/DAYLIGHT rules, from the VTIMEZONE blocks the file carries itself."""
    zones: dict[str, list[dict]] = {}
    for props in _blocks(lines, "VTIMEZONE"):
        tzid, rules, cur = "", [], None
        for name, _params, value in props:
            if name == "TZID":
                tzid = value.strip()
            elif name == "BEGIN" and value.upper() in ("STANDARD", "DAYLIGHT"):
                cur = {}
            elif name == "END" and cur is not None:
                if "offset" in cur and "start" in cur:
                    rules.append(cur)
                cur = None
            elif cur is not None:
                if name == "TZOFFSETTO" and _offset(value) is not None:
                    cur["offset"] = _offset(value)
                elif name == "DTSTART":
                    try:
                        cur["start"] = datetime.strptime(value.strip()[:15], "%Y%m%dT%H%M%S")
                    except ValueError:
                        pass
                elif name == "RRULE":
                    cur["rrule"] = dict(p.partition("=")[::2] for p in value.upper().split(";") if "=" in p)
        if tzid and rules:
            zones[tzid] = rules
    return zones


def _onset(rule: dict, year: int) -> datetime | None:
    """When this rule takes effect in `year`, in local wall time."""
    start, rr = rule["start"], rule.get("rrule")
    if not rr:
        return start if start.year == year else None
    if rr.get("FREQ") != "YEARLY" or start.year > year:
        return None
    month = int(rr.get("BYMONTH", start.month))
    m = re.fullmatch(r"([+-]?\d)?(MO|TU|WE|TH|FR|SA|SU)", rr.get("BYDAY", ""))
    if not m:
        return start.replace(year=year, month=month)
    nth, wd = int(m[1] or 1), _WEEKDAYS[m[2]]
    if nth > 0:
        first = datetime(year, month, 1)
        day = 1 + (wd - first.weekday()) % 7 + 7 * (nth - 1)
    else:
        nxt = datetime(year + (month == 12), month % 12 + 1, 1)
        last = nxt - timedelta(days=1)
        day = last.day - (last.weekday() - wd) % 7 - 7 * (-nth - 1)
    return datetime(year, month, day, start.hour, start.minute, start.second)


def _vtz_offset(rules: list[dict], local: datetime) -> timedelta | None:
    best = None
    for rule in rules:
        for year in (local.year, local.year - 1):
            on = _onset(rule, year)
            if on is not None and on <= local and (best is None or on > best[0]):
                best = (on, rule["offset"])
                break
    return best[1] if best else None


def _ics_time(value: str, params: dict[str, str], zones: dict | None = None,
              stats: dict | None = None) -> datetime | None:
    """To UTC. Zone order: the file's own VTIMEZONE, the system tz database, else this machine's local time."""
    value = value.strip()
    try:
        if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
            return datetime.strptime(value[:8], "%Y%m%d").replace(tzinfo=timezone.utc)
        if value.endswith("Z"):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        local = datetime.strptime(value, "%Y%m%dT%H%M%S")
    except ValueError:
        return None
    tzid = params.get("TZID", "").strip()
    if not tzid:
        return local.astimezone(timezone.utc)  # floating time: the user's own clock
    if zones and tzid in zones:
        off = _vtz_offset(zones[tzid], local)
        if off is not None:
            return (local - off).replace(tzinfo=timezone.utc)
    if ZoneInfo is not None:
        try:
            return local.replace(tzinfo=ZoneInfo(tzid)).astimezone(timezone.utc)
        except Exception:  # unknown zone, or no tz database (Windows without tzdata)
            pass
    if stats is not None:
        stats["tz_assumed_local"] += 1
    return local.astimezone(timezone.utc)


def parse_ics(text: str, self_emails: set[str], max_attendees: int, now: datetime,
              self_name: str | None = None) -> tuple[list[dict], dict]:
    """Past meetings with at least one other person. Big events are skipped as noise."""
    stats = {"future": 0, "cancelled": 0, "no_attendees": 0, "too_large": 0, "unnamed": 0, "tz_assumed_local": 0}
    out = []
    mine = {e.lower() for e in self_emails}
    lines = _unfold(text)
    zones = _vtimezones(lines)
    for props in _blocks(lines, "VEVENT"):
        get = lambda n: next(((v, p) for k, p, v in props if k == n), ("", {}))  # noqa: E731
        if get("STATUS")[0].strip().upper() == "CANCELLED":
            stats["cancelled"] += 1
            continue
        when = _ics_time(*get("DTSTART"), zones, stats)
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
