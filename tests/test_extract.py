from tieline.extract import (
    extract_identifiers,
    redact_hard_identifiers,
    sensitive_categories,
    suggest_entities,
)


def test_finds_emails_phones_urls():
    text = "Reach jane.doe@acme.io or +1 (617) 555-0142, see https://acme.io/team."
    ids = extract_identifiers(text)
    assert ids["emails"] == ["jane.doe@acme.io"]
    assert ids["phones"] == ["+1 (617) 555-0142"]
    assert ids["urls"] == ["https://acme.io/team"]


def test_suggests_orgs_by_legal_suffix():
    names = {(e["name"], e["kind"]) for e in suggest_entities("She joined Acme Robotics Inc. last year.")}
    assert ("Acme Robotics Inc", "org") in names


def test_suggests_person_names():
    names = {(e["name"], e["kind"]) for e in suggest_entities("I met Jane Doe at the summit.")}
    assert ("Jane Doe", "person") in names


def test_ignores_stopword_phrases():
    names = {e["name"] for e in suggest_entities("The Board met on Monday in January.")}
    assert "The Board" not in names
    assert not any("Monday" in n or "January" in n for n in names)


def test_org_words_not_also_reported_as_person():
    names = [e["name"] for e in suggest_entities("Contact Globex Holdings LLC today.")]
    assert names.count("Globex Holdings LLC") == 1
    assert "Globex Holdings" not in names


def test_suggestions_are_deduplicated():
    out = suggest_entities("Jane Doe said hi. Then Jane Doe left.")
    assert [e["name"] for e in out].count("Jane Doe") == 1


def test_redacts_ssn():
    assert redact_hard_identifiers("SSN 123-45-6789 on file") == "SSN [REDACTED] on file"


def test_redacts_luhn_valid_card_only():
    assert "[REDACTED]" in redact_hard_identifiers("card 4111 1111 1111 1111")
    assert redact_hard_identifiers("order 1234 5678 9012 3456") == "order 1234 5678 9012 3456"


def test_flags_sensitive_categories():
    assert sensitive_categories("He was diagnosed with cancer last spring") == {"health"}
    assert "politics" in sensitive_categories("donated to the Republican campaign")
    assert sensitive_categories("Quarterly revenue grew 12%") == set()


def test_org_match_does_not_span_lines():
    names = [e["name"] for e in suggest_entities("Acme names new CTO\nAcme Robotics Inc. announced")]
    assert "Acme Robotics Inc" in names
    assert not any(n.startswith("CTO") for n in names)


def test_job_title_prefix_stripped_from_org():
    names = [e["name"] for e in suggest_entities("as CEO Globex Holdings LLC grew")]
    assert "Globex Holdings LLC" in names
    assert not any(n.startswith("CEO") for n in names)
