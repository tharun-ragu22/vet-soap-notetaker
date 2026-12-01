"""format_soap_text / parse_soap_text: the flyout shows (and lets the vet edit) the
note as one block of text, and parse_soap_text turns that back into the four
sections so Copy & Inject can still place each one in its own AVImark box."""

import pytest

from vet_soap_notetaker.api_client import SoapNote
from vet_soap_notetaker.pipeline import format_soap_text, parse_soap_text


def test_parse_soap_text_reads_back_each_section():
    note = parse_soap_text(format_soap_text(SoapNote("s", "o", "a", "p")))

    assert (note.subjective, note.objective, note.assessment, note.plan) == ("s", "o", "a", "p")


@pytest.mark.parametrize(
    "sections",
    [
        ("Itchy ears x3 days.\nOwner: no diet change.", "T 101.5\nHR: 120", "Otitis externa", "Recheck in 2 weeks"),
        ("", "", "", ""),
        ("Bella: scratching", "Max: normal", "PLAN looks fine", "1. Clean ears\n2. Recheck"),
    ],
)
def test_parse_soap_text_round_trips_format_soap_text(sections):
    text = format_soap_text(SoapNote(*sections))

    note = parse_soap_text(text)

    assert (note.subjective, note.objective, note.assessment, note.plan) == sections
    assert format_soap_text(note) == text


def test_parse_soap_text_keeps_the_vets_edits_inside_a_section():
    text = "SUBJECTIVE: s, edited\nand a new line\nOBJECTIVE: o\nASSESSMENT: a\nPLAN: p"

    note = parse_soap_text(text)

    assert note.subjective == "s, edited\nand a new line"
    assert note.plan == "p"


@pytest.mark.parametrize(
    "text",
    [
        "SUBJECTIVE: s\nASSESSMENT: a\nPLAN: p",  # a header deleted
        "OBJECTIVE: o\nSUBJECTIVE: s\nASSESSMENT: a\nPLAN: p",  # headers reordered
        "Just some text the vet typed",
        "",
    ],
)
def test_parse_soap_text_returns_none_when_the_headers_were_edited_away(text):
    assert parse_soap_text(text) is None
