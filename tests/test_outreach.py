import pytest

from tieline.outreach import DEFAULT_VOICE, draft, humanize, infer_style, pick_tone, render, validate_voice

CTX = {"name": "Maya Chen", "first_name": "Maya", "org": "Northwind Labs", "my_name": "Ben Vaccaro",
       "hook": "the Northwind Labs partnerships post", "mutual": "Lucas Ferreira", "strength_to_you": 1.2,
       "types": ["works_at"], "tone_override": None}


def test_render_fills_fields_and_reports_unknown():
    text, unknown = render("Hi {first_name} from {org}, {nope}", {"first_name": "Maya", "org": "Northwind"})
    assert text == "Hi Maya from Northwind, {nope}"
    assert unknown == ["nope"]


def test_humanize_texts_like_a_person():
    out = humanize("Hey Maya!! I am around next week. Would you like to see https://Example.com/Deck?\n\nThanks,\nBen",
                   {"lowercase": True, "contractions": True, "drop_sign_off": True, "max_exclaim": 1,
                    "drop_final_period": True})
    assert out == "hey maya! i'm around next week. would you like to see https://Example.com/Deck?"


def test_humanize_noop_without_style():
    text = "Dear Maya,\n\nI am writing.\n\nBest regards,\nBen"
    assert humanize(text, {}) == text


def test_pick_tone_order():
    v = DEFAULT_VOICE
    assert pick_tone({**CTX, "tone_override": "formal", "strength_to_you": 9}, v, 4.0, ("invested_in",))[0] == "formal"
    assert pick_tone({**CTX, "strength_to_you": 5.0}, v, 4.0, ("invested_in",)) == ("casual", "close tie (strength 5.0)")
    assert pick_tone({**CTX, "types": ["invested_in"]}, v, 4.0, ("invested_in",))[0] == "formal"
    assert pick_tone(CTX, v, 4.0, ("invested_in",)) == ("warm", "you have a direct tie (strength 1.2)")
    assert pick_tone({**CTX, "strength_to_you": 0}, v, 4.0, ("invested_in",)) == ("formal", "no direct tie yet; this is a cold or intro message")


def test_draft_uses_tone_and_only_real_facts():
    d = draft({**CTX, "strength_to_you": 5.0}, DEFAULT_VOICE, goal="I'd love to hear how you think about field robotics.")
    assert d["tone"] == "casual"
    assert d["body"] == d["body"].lower()
    assert "lucas ferreira" in d["body"] and "field robotics" in d["body"]
    cold = draft({**CTX, "strength_to_you": 0, "hook": "", "mutual": ""}, DEFAULT_VOICE)
    assert cold["tone"] == "formal" and cold["body"].startswith("Dear Maya,")
    assert "Lucas" not in cold["body"] and "came across" not in cold["body"]
    assert cold["subject"]


def test_draft_with_explicit_unknown_tone_is_an_error():
    with pytest.raises(ValueError, match="tone"):
        draft(CTX, DEFAULT_VOICE, tone="pirate")


def test_infer_style_from_lowercase_samples():
    style = infer_style(["hey! are you around thursday? lmk", "ya that works, see you then", "i'm in, thanks"])
    assert style["lowercase"] and style["drop_sign_off"] and style["drop_final_period"]
    formal = infer_style(["Dear Ms. Chen,\n\nThank you for your time.\n\nBest regards,\nBen"])
    assert not formal["lowercase"] and not formal["drop_sign_off"]


def test_validate_voice_merges_defaults_and_limits():
    v = validate_voice({"default_tone": "casual", "samples": ["hey"],
                        "tones": {"casual": {"body": "yo {first_name}"}}})
    assert v["tones"]["casual"]["body"] == "yo {first_name}"
    assert v["tones"]["formal"] == DEFAULT_VOICE["tones"]["formal"]
    assert v["tones"]["casual"]["style"] == DEFAULT_VOICE["tones"]["casual"]["style"]
    with pytest.raises(ValueError, match="default_tone"):
        validate_voice({"default_tone": "nope"})
    with pytest.raises(ValueError, match="samples"):
        validate_voice({"samples": ["x" * 5000]})
    with pytest.raises(ValueError, match="style"):
        validate_voice({"tones": {"warm": {"style": {"lowercase": "yes"}}}})


def test_goal_replaces_the_tone_default_ask_so_there_is_one_ask():
    for tone in DEFAULT_VOICE["tones"]:
        plain = draft(CTX, DEFAULT_VOICE, tone=tone)
        assert plain["body"].count("?") == 1, (tone, plain["body"])
        asked = draft(CTX, DEFAULT_VOICE, tone=tone, goal="Want to grab coffee next week?")
        assert asked["body"].count("?") == 1, (tone, asked["body"])
        assert "coffee" in asked["body"] and "call" not in asked["body"]
    v = validate_voice({"tones": {"warm": {"ask": "Lunch soon?"}}})
    assert draft(CTX, v, tone="warm")["body"].count("Lunch soon?") == 1
    with pytest.raises(ValueError, match="ask"):
        validate_voice({"tones": {"warm": {"ask": 3}}})
