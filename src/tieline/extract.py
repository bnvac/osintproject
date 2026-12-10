"""Heuristic extraction. Pure functions, no network, no models.

Suggestions are only suggestions: the extension shows them to the user, who
confirms which entities a capture is actually about. That keeps bad joins
out of the graph.
"""

from __future__ import annotations

import re

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE = re.compile(r"(?<![\w-])(?:\+\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]\d{4}(?![\w-])")
_URL = re.compile(r"https?://[^\s<>\"'\])]+")
_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CARD = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")

_ORG_SUFFIX = r"(?:Inc|LLC|L\.L\.C|Ltd|Limited|Corp|Corporation|GmbH|PLC|LLP|AG|Co|Company)"
_ORG = re.compile(rf"\b((?:[A-Z][\w&'’-]*[ \t]+){{1,5}}{_ORG_SUFFIX})\b\.?")
_CAP_RUN = re.compile(r"\b[A-Z][a-z][\w'’-]*(?:[ \t]+[A-Z][a-z][\w'’-]*){1,3}\b")

_LEADING_STOP = {
    "The", "A", "An", "This", "That", "These", "Those", "Then", "When", "While", "After", "Before",
    "At", "In", "On", "By", "For", "From", "With", "Contact", "Meet", "Met", "Ask", "Call", "Email",
    "She", "He", "They", "We", "You", "It", "His", "Her", "Their", "Our", "My", "Dear", "Hi", "Hello",
    "Thanks", "And", "But", "Or", "If", "As", "Mr", "Mrs", "Ms", "Dr", "Prof",
    "CEO", "CTO", "CFO", "COO", "CMO", "CIO", "VP", "SVP", "EVP", "President", "Chair", "Chairman",
    "Director", "Founder", "Cofounder", "Partner", "Former", "Ex", "Our", "Your", "New",
}
_ANY_STOP = {
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
    "January", "February", "March", "April", "May", "June", "July", "August", "September",
    "October", "November", "December", "Board", "Team", "Street", "Avenue", "Road", "University",
    "College", "School", "Department", "Office", "New", "North", "South", "East", "West", "United",
}

SENSITIVE = {
    "health": r"diagnos\w*|cancer|chemotherapy|\bhiv\b|pregnan\w*|therap(?:y|ist)|depression|mental health|"
              r"medication|rehab\w*|disabilit\w*|illness|surgery",
    "religion": r"church|mosque|synagogue|religio\w*|christian|muslim|jewish|hindu|buddhist|atheist|catholic|mormon",
    "politics": r"republican|democrat\w*|\bgop\b|voted for|political (?:party|affiliation)|campaign donation",
    "sexuality": r"\bgay\b|lesbian|bisexual|transgender|\bqueer\b|sexual orientation|lgbt\w*",
    "criminal": r"arrest\w*|convict\w*|felony|mugshot|criminal record",
    "home_address": r"home address|lives at",
}
_SENSITIVE = {k: re.compile(v, re.IGNORECASE) for k, v in SENSITIVE.items()}


def _unique(items):
    seen, out = set(), []
    for i in items:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def extract_identifiers(text: str) -> dict[str, list[str]]:
    return {
        "emails": _unique(_EMAIL.findall(text)),
        "phones": _unique(m.group(0) for m in _PHONE.finditer(text)),
        "urls": _unique(u.rstrip(".,;:!?") for u in _URL.findall(text)),
    }


def _strip_leading(words: list[str]) -> list[str]:
    while words and words[0] in _LEADING_STOP:
        words = words[1:]
    return words


def suggest_entities(text: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    org_spans: list[tuple[int, int]] = []

    for m in _ORG.finditer(text):
        words = _strip_leading(m.group(1).split())
        if len(words) >= 2:
            out.append({"name": " ".join(words), "kind": "org"})
            org_spans.append(m.span())

    for m in _CAP_RUN.finditer(text):
        if any(s <= m.start() < e or s < m.end() <= e for s, e in org_spans):
            continue
        words = _strip_leading(m.group(0).split())
        if 2 <= len(words) <= 3 and not any(w in _ANY_STOP for w in words):
            out.append({"name": " ".join(words), "kind": "person"})

    seen, uniq = set(), []
    for e in out:
        key = (e["name"].casefold(), e["kind"])
        if key not in seen:
            seen.add(key)
            uniq.append(e)
    return uniq


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def redact_hard_identifiers(text: str) -> str:
    """Always-on: SSNs and Luhn-valid card numbers never reach storage."""
    text = _SSN.sub("[REDACTED]", text)

    def card(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        return "[REDACTED]" if 13 <= len(digits) <= 19 and _luhn_ok(digits) else m.group(0)

    return _CARD.sub(card, text)


def sensitive_categories(text: str) -> set[str]:
    return {name for name, rx in _SENSITIVE.items() if rx.search(text)}
