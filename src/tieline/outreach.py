"""Outreach drafts in your own voice. Pure functions.

A voice profile holds your tones (templates plus style rules) and a few real messages you wrote.
Tieline picks a tone from the relationship, fills the template with facts from the graph only
(no invented history), then applies the tone's style: lowercase texting, contractions, no
sign-off. Agents get the same context and samples so they can rewrite in your voice.
"""

from __future__ import annotations

import copy
import re

STYLE_KEYS = {"lowercase": bool, "contractions": bool, "drop_sign_off": bool, "drop_final_period": bool,
              "max_exclaim": int}
MAX_TONES, MAX_TEMPLATE, MAX_SAMPLES, MAX_SAMPLE = 12, 4000, 5, 2000

DEFAULT_VOICE: dict = {
    "default_tone": "warm",    # people you have a tie with
    "close_tone": "casual",    # strong ties
    "cold_tone": "formal",     # no direct tie yet
    "samples": [],
    "tones": {
        # {ask} is your goal when you give one, otherwise the tone's own "ask". One ask per message.
        "formal": {
            "subject": "Introduction from {my_name}",
            "body": "Dear {first_name},\n\n{hook_line}{mutual_line}I'm {my_name}. {ask}\n\nBest regards,\n{my_name}",
            "ask": "I'd value your perspective. Would you have 20 minutes in the next couple of weeks?",
            "style": {},
        },
        "warm": {
            "subject": "Quick hello",
            "body": "Hi {first_name},\n\n{hook_line}{mutual_line}{ask}\n\nThanks,\n{my_first}",
            "ask": "I'd love to compare notes. Up for a quick call next week?",
            "style": {"contractions": True},
        },
        "casual": {
            "subject": "",
            "body": "hey {first_name}! {hook_line}{mutual_line}{ask}",
            "ask": "would love to catch up, free for a quick call this week?",
            "style": {"lowercase": True, "contractions": True, "drop_sign_off": True, "drop_final_period": True,
                      "max_exclaim": 1},
        },
    },
}

_CONTRACTIONS = [
    ("i am", "i'm"), ("i would", "i'd"), ("i will", "i'll"), ("i have", "i've"), ("you are", "you're"),
    ("we are", "we're"), ("it is", "it's"), ("that is", "that's"), ("do not", "don't"), ("does not", "doesn't"),
    ("cannot", "can't"), ("can not", "can't"), ("would not", "wouldn't"), ("will not", "won't"),
    ("let us", "let's"), ("there is", "there's"),
]
_SIGN_OFF = re.compile(r"^(thanks|thank you|thanks so much|best|best regards|kind regards|regards|cheers|"
                       r"sincerely|warmly|all the best|talk soon)[,!.]?$", re.I)
_URLISH = re.compile(r"^(https?://|www\.)|@|\.(com|org|net|io)(/|$)", re.I)


def render(template: str, fields: dict) -> tuple[str, list[str]]:
    unknown: list[str] = []

    def sub(m: re.Match) -> str:
        key = m.group(1)
        if key in fields:
            return str(fields[key] or "")
        unknown.append(key)
        return m.group(0)

    text = re.sub(r"\{(\w+)\}", sub, template)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r" +([,.!?])", r"\1", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip(), unknown


def _match_case(src: str, repl: str) -> str:
    return repl[0].upper() + repl[1:] if src[:1].isupper() else repl


def humanize(text: str, style: dict) -> str:
    if style.get("drop_sign_off"):
        lines = text.rstrip().split("\n")
        if len(lines) >= 2 and _SIGN_OFF.match(lines[-2].strip()) and len(lines[-1].split()) <= 3:
            lines = lines[:-2]
        elif lines and _SIGN_OFF.match(lines[-1].strip()):
            lines = lines[:-1]
        text = "\n".join(lines).rstrip()
    if style.get("contractions"):
        for long, short in _CONTRACTIONS:
            text = re.sub(rf"\b{long}\b", lambda m, s=short: _match_case(m.group(0), s), text, flags=re.I)
    if "max_exclaim" in style:
        text = re.sub(r"!{2,}", "!", text)
        keep = max(0, int(style["max_exclaim"]))
        count = 0

        def cap(m: re.Match) -> str:
            nonlocal count
            count += 1
            return "!" if count <= keep else "."

        text = re.sub(r"!", cap, text)
    if style.get("lowercase"):
        text = "".join(tok if _URLISH.search(tok) else tok.lower() for tok in re.split(r"(\s+)", text))
    if style.get("drop_final_period"):
        text = re.sub(r"\.\s*$", "", text.rstrip())
    return text


def pick_tone(ctx: dict, voice: dict, close_strength: float, formal_relations) -> tuple[str, str]:
    tones = voice["tones"]
    if ctx.get("tone_override") in tones:
        return ctx["tone_override"], "you set this tone for them"
    strength = float(ctx.get("strength_to_you") or 0)
    if strength >= close_strength and voice["close_tone"] in tones:
        return voice["close_tone"], f"close tie (strength {strength:.1f})"
    formal = sorted(set(ctx.get("types") or ()) & set(formal_relations))
    if formal and voice["cold_tone"] in tones:
        return voice["cold_tone"], f"formal relationship ({', '.join(formal)})"
    if strength > 0:
        return voice["default_tone"], f"you have a direct tie (strength {strength:.1f})"
    return voice["cold_tone"], "no direct tie yet; this is a cold or intro message"


def draft(ctx: dict, voice: dict, tone: str | None = None, goal: str = "",
          close_strength: float = 4.0, formal_relations=("invested_in", "board_member_of", "board")) -> dict:
    if tone is not None and tone not in voice["tones"]:
        raise ValueError(f"unknown tone {tone!r}; have {', '.join(voice['tones'])}")
    reason = "you picked this tone"
    if tone is None:
        tone, reason = pick_tone(ctx, voice, close_strength, formal_relations)
    t = voice["tones"][tone]
    my_name = ctx.get("my_name") or "me"
    fields = {
        "name": ctx.get("name", ""), "first_name": ctx.get("first_name") or ctx.get("name", ""),
        "org": ctx.get("org") or "", "my_name": my_name, "my_first": my_name.split()[0],
        "hook": ctx.get("hook") or "", "mutual": ctx.get("mutual") or "",
        "ask": goal.strip() or t.get("ask") or "I'd love to compare notes sometime.",
        "hook_line": f"I came across {ctx['hook']} and thought of you. " if ctx.get("hook") else "",
        "mutual_line": f"We're both connected to {ctx['mutual']}. " if ctx.get("mutual") else "",
    }
    body, unknown = render(t["body"], fields)
    subject, unknown_s = render(t.get("subject", ""), fields)
    style = t.get("style", {})
    return {"tone": tone, "reason": reason, "subject": humanize(subject, {k: v for k, v in style.items()
                                                                          if k == "lowercase"}),
            "body": humanize(body, style), "unknown_fields": sorted(set(unknown + unknown_s)), "style": style}


def infer_style(samples: list[str]) -> dict:
    """Read a few of your real messages and guess how you write."""
    texts = [s.strip() for s in samples if s and s.strip()]
    if not texts:
        return {k: False for k in STYLE_KEYS if k != "max_exclaim"} | {"max_exclaim": 1}
    starts = [m.group(1) for t in texts for m in re.finditer(r"(?:^|[.!?]\s+|\n)([A-Za-z])", t)]
    lower_share = sum(c.islower() for c in starts) / max(len(starts), 1)
    signed = any(_SIGN_OFF.match(line.strip()) for t in texts for line in t.split("\n")[-3:])
    short_forms = sum(len(re.findall(r"\b\w+'(m|re|s|d|ll|ve|t)\b", t, re.I)) for t in texts)
    long_forms = sum(len(re.findall(rf"\b{lng}\b", t, re.I)) for t in texts for lng, _ in _CONTRACTIONS)
    periods = sum(t.rstrip().endswith(".") for t in texts) / len(texts)
    return {
        "lowercase": lower_share >= 0.6,
        "contractions": short_forms >= long_forms,
        "drop_sign_off": not signed,
        "drop_final_period": periods < 0.5,
        "max_exclaim": max(t.count("!") for t in texts),
    }


def validate_voice(raw: dict) -> dict:
    """Merge a submitted voice profile over the defaults, checking types and sizes."""
    if not isinstance(raw, dict):
        raise ValueError("voice must be an object")
    voice = copy.deepcopy(DEFAULT_VOICE)
    tones = raw.get("tones", {})
    if not isinstance(tones, dict) or len(set(tones) | set(voice["tones"])) > MAX_TONES:
        raise ValueError(f"tones must be an object with at most {MAX_TONES} tones")
    for name, t in tones.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,23}", name):
            raise ValueError(f"tone name {name!r} must be short lowercase letters, digits, - or _")
        if not isinstance(t, dict):
            raise ValueError(f"tone {name}: must be an object")
        base = voice["tones"].get(name, {"subject": "", "body": "", "ask": "", "style": {}})
        for key in ("subject", "body"):
            v = t.get(key, base[key])
            if not isinstance(v, str) or len(v) > MAX_TEMPLATE:
                raise ValueError(f"tone {name}: {key} must be text under {MAX_TEMPLATE} characters")
            base[key] = v
        ask = t.get("ask", base.get("ask", ""))
        if not isinstance(ask, str) or len(ask) > 1000:
            raise ValueError(f"tone {name}: ask must be text under 1000 characters")
        base["ask"] = ask
        style = t.get("style", base["style"])
        if not isinstance(style, dict) or any(k not in STYLE_KEYS or type(v) is not STYLE_KEYS[k]
                                              for k, v in style.items()):
            raise ValueError(f"tone {name}: style keys are {', '.join(STYLE_KEYS)} with true/false"
                             " (max_exclaim: a number)")
        base["style"] = dict(style)
        if not base["body"].strip():
            raise ValueError(f"tone {name}: body must not be empty")
        voice["tones"][name] = base
    for key in ("default_tone", "close_tone", "cold_tone"):
        v = raw.get(key, voice[key])
        if v not in voice["tones"]:
            raise ValueError(f"{key} must name one of your tones: {', '.join(voice['tones'])}")
        voice[key] = v
    samples = raw.get("samples", [])
    if not isinstance(samples, list) or len(samples) > MAX_SAMPLES or not all(
            isinstance(s, str) and len(s) <= MAX_SAMPLE for s in samples):
        raise ValueError(f"samples must be at most {MAX_SAMPLES} messages of up to {MAX_SAMPLE} characters")
    voice["samples"] = [s.strip() for s in samples if s.strip()]
    return voice
