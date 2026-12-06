"""Jaldi export parsing and mapping (no database). Sample values are made up."""

from datetime import UTC, datetime

from app.services.jaldi_migration import (
    campaign_profile,
    lead_source,
    parse_agent,
    parse_jaldi_notes,
    parse_jaldi_time,
    parse_labels,
    uuid7,
)

NEW_FORMAT = """have_you_taken_any_english_proficiency_test_(ielts_/_pte)?: yes_ielts_6_bands
full_name: Ali Raza
city: Faisalabad
what's_your_age?: 31
phone_number: +923001234567
what_is_your_highest_level_of_education?: bachelors_degree
email: ali.raza@example.com



------------------------
Facebook source information:
Ad name: Ad 2
Adset name: Skilled 25-45
Campaign name: CAN Skilled Nov25 Lahore
Form name: Skilled assessment form
Created at: 2025-11-20T09:12:33+0000
"""

OLD_FORMAT = """can_you_invest_minimum_of_$100,000? - yes
full_name - Sara Khan
phone_number - +923331112222
email - sara@example.com
whatsapp_number - 0333-1112222
Created at - 2024-07-05T09:41:10+0000
"""


def test_new_format_notes_split_into_answers_and_facebook_block():
    parts = parse_jaldi_notes(NEW_FORMAT)
    assert parts.facebook is True
    assert parts.answers["full_name"] == "Ali Raza"
    assert parts.answers["what_is_your_highest_level_of_education?"] == "bachelors degree"
    assert parts.answers["email"] == "ali.raza@example.com"  # emails keep their underscores
    assert parts.ad_source == {
        "ad_name": "Ad 2",
        "adset_name": "Skilled 25-45",
        "campaign_name": "CAN Skilled Nov25 Lahore",
        "form_name": "Skilled assessment form",
        "created_at": "2025-11-20T09:12:33+0000",
    }
    assert parts.created_at == datetime(2025, 11, 20, 9, 12, 33, tzinfo=UTC)
    assert parts.rest is None


def test_old_dash_format_notes():
    parts = parse_jaldi_notes(OLD_FORMAT)
    assert parts.facebook is False
    assert parts.answers["can_you_invest_minimum_of_$100,000?"] == "yes"
    assert parts.answers["whatsapp_number"] == "0333-1112222"
    assert parts.created_at == datetime(2024, 7, 5, 9, 41, 10, tzinfo=UTC)
    assert "Created at" not in parts.answers


def test_free_text_stays_a_note():
    for text in ("Called - no answer", "Called: no answer", "Met at the Lahore event.\nWants D2."):
        parts = parse_jaldi_notes(text)
        assert parts.answers == {} and parts.rest == text.replace("\n", "\n").strip()
    mixed = parse_jaldi_notes("full_name: Ali\nemail: a@example.com\nCalled twice, no answer")
    assert mixed.answers == {"full_name": "Ali", "email": "a@example.com"}
    assert mixed.rest == "Called twice, no answer"
    assert parse_jaldi_notes("").answers == {} and parse_jaldi_notes(None).rest is None


def test_labels_agents_and_times():
    assert parse_labels("['Cold', 'Lost']") == ["Cold", "Lost"]
    assert parse_labels("['Ineligible ']") == ["Ineligible"]
    assert parse_labels("") == []
    assert parse_agent("'2052-Raza Shahid'") == (2052, "Raza Shahid")
    assert parse_agent("") is None
    assert parse_jaldi_time("2025-11-20 09:12:33 UTC") == datetime(
        2025, 11, 20, 9, 12, 33, tzinfo=UTC
    )
    assert parse_jaldi_time("2026-01-04 10:00:00+05:00").utcoffset().total_seconds() == 5 * 3600
    assert parse_jaldi_time("") is None


def test_campaign_profiles():
    def p(name):
        c = campaign_profile(name)
        return c.source, c.campaign_type, c.program, c.markets

    assert p("Feb25-D2-LHE-ISL") == (
        "facebook", "paid_social", "Portugal D2 Entrepreneur Visa", ("Lahore", "Islamabad")
    )  # fmt: skip
    assert p("USA E2 - Lahore")[2:] == ("USA E-2 Treaty Investor", ("Lahore",))
    assert p("PAK CAN/E2 AUG24")[2] is None  # mixed programmes
    assert p("Website- CBI/RBI Assessment")[:3] == (
        "webhook", "website", "Citizenship / Residency by Investment"
    )  # fmt: skip
    assert p("Event - Lahore - Oct23")[:2] == ("event", "event")
    assert p("Doha Event July24")[3] == ("Doha",)
    assert p("IFV - UK - June 2026")[2] == "UK Innovator Founder Visa"
    assert p("KSA EB5 AUG24 2")[2:] == ("USA EB-5 Investor", ("KSA",))
    assert p("Manual Leads")[:2] == ("manual", "manual")
    assert p("WhatsApp Leads Pakistan")[0] == "whatsapp"
    assert p("Campaign - Open (Caribbean)")[2] == "Caribbean Citizenship by Investment"


def test_lead_source_rules():
    fb = parse_jaldi_notes(NEW_FORMAT)
    plain = parse_jaldi_notes(OLD_FORMAT)
    assert lead_source("D2 Feb26", fb, NEW_FORMAT) == "facebook"
    assert lead_source("July24 SUV", plain, OLD_FORMAT) == "csv"
    assert lead_source("Website - Contact Us", plain, OLD_FORMAT) == "webhook"
    assert lead_source("", plain, OLD_FORMAT) == "manual"
    assert lead_source("D2 Feb26", plain, "came from TikTok ad") == "tiktok"


def test_uuid7_is_time_ordered_and_version_7():
    early = uuid7(datetime(2023, 10, 10, tzinfo=UTC))
    late = uuid7(datetime(2026, 12, 5, tzinfo=UTC))
    assert early.version == 7 and late.version == 7 and early < late
