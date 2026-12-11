import mailbox
from datetime import datetime, timezone

from tieline.imports import mail_records, name_from_email, parse_ics, parse_linkedin_csv, parse_vcards

NOW = datetime(2026, 12, 10, tzinfo=timezone.utc)

LINKEDIN = '''Notes:
"When exporting your connection data, you may notice that some of the email addresses are missing."

First Name,Last Name,URL,Email Address,Company,Position,Connected On
Maya,Chen,https://www.linkedin.com/in/mayachen,maya@northwind.example,Northwind Labs,Head of Partnerships,03 Dec 2024
Theo,Okafor,https://www.linkedin.com/in/theo,,Kestrel Robotics,Founder,"15 Mar 2023"
,,,,,,
'''


def test_linkedin_csv_skips_preamble_and_maps_fields():
    recs = parse_linkedin_csv(LINKEDIN)
    assert [r["people"][0]["name"] for r in recs] == ["Maya Chen", "Theo Okafor"]
    maya = recs[0]
    assert maya["people"][0] == {"name": "Maya Chen", "org": "Northwind Labs", "role": "Head of Partnerships"}
    assert maya["when"] == datetime(2024, 12, 3, tzinfo=timezone.utc)
    assert maya["key"] == "linkedin:https://www.linkedin.com/in/mayachen"
    assert maya["url"] == "https://www.linkedin.com/in/mayachen"
    assert maya["relation"] == "knows" and "linkedin" in maya["tags"]
    assert "maya@northwind.example" in maya["text"]


def test_linkedin_csv_without_header_is_an_error():
    import pytest
    with pytest.raises(ValueError, match="First Name"):
        parse_linkedin_csv("a,b,c\n1,2,3\n")


VCF = (
    "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Priya Raman\r\nN:Raman;Priya;;;\r\nORG:Harbor & Pine;Investments\r\n"
    "TITLE:Partner\r\nEMAIL;TYPE=work:priya@harbor.example\r\nNOTE:Met at the robotics dinner\\, Boston\r\n"
    "UID:abc-123\r\nEND:VCARD\r\n"
    "BEGIN:VCARD\r\nVERSION:4.0\r\nN:Lindqvist;Ava;;;\r\nEMAIL:ava@bright\r\n line.example\r\nEND:VCARD\r\n"
    "BEGIN:VCARD\r\nVERSION:3.0\r\nTEL:555-0100\r\nEND:VCARD\r\n"
)


def test_vcards_parse_names_orgs_and_folded_lines():
    recs = parse_vcards(VCF)
    assert [r["people"][0]["name"] for r in recs] == ["Priya Raman", "Ava Lindqvist"]
    assert recs[0]["people"][0]["org"] == "Harbor & Pine" and recs[0]["people"][0]["role"] == "Partner"
    assert recs[0]["key"] == "vcard:abc-123"
    assert "Met at the robotics dinner, Boston" in recs[0]["text"]
    assert "ava@brightline.example" in recs[1]["text"]
    assert recs[1]["key"].startswith("vcard:")


ICS = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
    "BEGIN:VEVENT\r\nUID:m1\r\nSUMMARY:Coffee with Maya\r\nDTSTART:20261201T150000Z\r\n"
    "ORGANIZER;CN=Ben Vaccaro:mailto:ben@example.com\r\n"
    "ATTENDEE;CN=\"Chen, Maya\";PARTSTAT=ACCEPTED:mailto:maya@northwind.example\r\n"
    "ATTENDEE;CN=Ben Vaccaro:mailto:ben@example.com\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:m2\r\nSUMMARY:Board sync\r\nDTSTART;TZID=America/New_York:20261120T090000\r\n"
    "ATTENDEE:mailto:theo.okafor@kestrel.example\r\nATTENDEE:mailto:x@y.example\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:future\r\nSUMMARY:Later\r\nDTSTART;VALUE=DATE:20270105\r\n"
    "ATTENDEE;CN=Sam Rivera:mailto:sam@kestrel.example\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:cancel\r\nSTATUS:CANCELLED\r\nSUMMARY:Nope\r\nDTSTART:20261101T150000Z\r\n"
    "ATTENDEE;CN=Sam Rivera:mailto:sam@kestrel.example\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:solo\r\nSUMMARY:Focus time\r\nDTSTART:20261102T150000Z\r\nEND:VEVENT\r\n"
    "END:VCALENDAR\r\n"
)


def test_ics_meetings_become_met_records_without_you():
    recs, stats = parse_ics(ICS, self_emails={"ben@example.com"}, max_attendees=25, now=NOW)
    assert [r["key"] for r in recs] == ["ics:m1:2026-12-01T15:00:00+00:00", "ics:m2:2026-11-20T14:00:00+00:00"]
    coffee = recs[0]
    assert coffee["people"] == [{"name": "Maya Chen"}] and coffee["relation"] == "met"
    assert coffee["title"] == "Coffee with Maya" and coffee["kind"] == "meeting"
    assert [p["name"] for p in recs[1]["people"]] == ["Theo Okafor"]  # x@y has no derivable name
    assert stats == {"future": 1, "cancelled": 1, "no_attendees": 1, "too_large": 0, "unnamed": 1}


def test_ics_large_meetings_are_noise():
    recs, stats = parse_ics(ICS, self_emails={"ben@example.com"}, max_attendees=1, now=NOW)
    assert [r["key"].split(":")[1] for r in recs] == ["m1"]
    assert stats["too_large"] == 1


def test_name_from_email():
    assert name_from_email("jane.doe@x.com") == "Jane Doe"
    assert name_from_email("theo_okafor@x.com") == "Theo Okafor"
    assert name_from_email("jdoe@x.com") is None
    assert name_from_email("no-reply@x.com") is None


def _mbox(tmp_path, msgs):
    path = tmp_path / "all.mbox"
    box = mailbox.mbox(path)
    for frm, to, date in msgs:
        m = mailbox.mboxMessage()
        m["From"], m["To"], m["Date"], m["Subject"] = frm, to, date, "private subject"
        m.set_payload("private body")
        box.add(m)
    box.flush()
    box.close()
    return path


def test_mail_records_need_a_reply_from_you_and_ignore_bodies(tmp_path):
    path = _mbox(tmp_path, [
        ("Ben <ben@example.com>", "Maya Chen <maya@northwind.example>", "Mon, 01 Dec 2026 10:00:00 +0000"),
        ("Maya Chen <maya@northwind.example>", "ben@example.com", "Tue, 02 Dec 2026 10:00:00 +0000"),
        ("Newsletter <news@shop.example>", "ben@example.com", "Wed, 03 Dec 2026 10:00:00 +0000"),
        ("Ben <ben@example.com>", "Theo Okafor <theo@kestrel.example>", "Thu, 20 Nov 2026 10:00:00 +0000"),
    ])
    recs, info = mail_records(path, self_emails=set())
    assert info["self_emails"] == ["ben@example.com"]  # inferred: most frequent sender
    by = {r["people"][0]["name"]: r for r in recs}
    assert set(by) == {"Maya Chen", "Theo Okafor"}
    maya = by["Maya Chen"]
    assert maya["key"] == "mail:maya@northwind.example" and maya["relation"] == "emails"
    assert maya["when"] == datetime(2026, 12, 2, 10, tzinfo=timezone.utc)
    assert "1 sent, 1 received" in maya["text"]
    assert "private" not in maya["text"] and "private" not in maya["title"]
