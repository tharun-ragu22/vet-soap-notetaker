from pydantic_evals.evaluators import EvaluatorContext

from vet_soap_notetaker_backend.llm.evals.note_generation.cases import CASES
from vet_soap_notetaker_backend.llm.evals.note_generation.evaluators import (
    AvoidsPhrases,
    FieldKeywordCoverage,
    HasAllSoapFields,
    NoCrossContamination,
    PatientCount,
    expected_patients,
)
from vet_soap_notetaker_backend.schemas import SoapNote


def _note(name=None, subjective="s", objective="o", assessment="a", plan="p"):
    return SoapNote(subjective, objective, assessment, plan, patient_name=name)


def _ctx(output, metadata):
    return EvaluatorContext(
        name="case",
        inputs="transcript",
        metadata=metadata,
        expected_output=None,
        output=output,
        duration=1.0,
        _span_tree=None,
        attributes={},
        metrics={},
    )


TWO_DOGS = {
    "patients": [
        {"name": "Bella", "must_include": {"assessment": ["otitis"]},
         "must_not_include": ["carprofen"]},
        {"name": "Max", "must_include": {"plan": ["carprofen"]},
         "must_not_include": ["otitis"]},
    ]
}
BELLA = _note("Bella", assessment="Otitis externa")
MAX = _note("Max", plan="Carprofen for five days")


# --- expected_patients ------------------------------------------------------------


def test_a_case_without_patients_expects_one_animal_with_its_top_level_keywords():
    metadata = {"must_include": {"plan": ["rabies"]}}

    assert expected_patients(metadata) == [{"must_include": {"plan": ["rabies"]}}]
    assert expected_patients(None) == [{}]


def test_a_case_with_patients_expects_each_of_them():
    assert expected_patients(TWO_DOGS) == TWO_DOGS["patients"]


# --- PatientCount --------------------------------------------------------------------


def test_patient_count_passes_only_with_one_note_per_expected_animal():
    assert PatientCount().evaluate(_ctx([BELLA, MAX], TWO_DOGS)).value is True
    one = PatientCount().evaluate(_ctx([BELLA], TWO_DOGS))
    assert one.value is False and "1" in one.reason and "2" in one.reason
    assert PatientCount().evaluate(_ctx([BELLA], {})).value is True
    assert PatientCount().evaluate(_ctx([BELLA, MAX], {})).value is False


# --- HasAllSoapFields ------------------------------------------------------------------


def test_has_all_soap_fields_checks_every_note():
    assert HasAllSoapFields().evaluate(_ctx([BELLA, MAX], TWO_DOGS)) is True
    assert HasAllSoapFields().evaluate(_ctx([BELLA, _note("Max", plan=" ")], TWO_DOGS)) is False
    assert HasAllSoapFields().evaluate(_ctx([], TWO_DOGS)) is False


# --- FieldKeywordCoverage ----------------------------------------------------------------


def test_keyword_coverage_grades_each_animal_against_its_own_note_by_name():
    # Order doesn't matter: notes are matched to animals by name.
    assert FieldKeywordCoverage().evaluate(_ctx([MAX, BELLA], TWO_DOGS)) == 1.0


def test_keyword_coverage_counts_a_missing_animal_as_all_misses():
    assert FieldKeywordCoverage().evaluate(_ctx([BELLA], TWO_DOGS)) == 0.5


def test_keyword_coverage_does_not_credit_keywords_found_in_another_animals_note():
    swapped = [_note("Bella", plan="carprofen"), _note("Max", assessment="otitis")]

    assert FieldKeywordCoverage().evaluate(_ctx(swapped, TWO_DOGS)) == 0.0


def test_unnamed_animals_take_the_notes_left_after_named_ones_are_matched():
    metadata = {"patients": [
        {"must_include": {"plan": ["nail trim"]}},
        {"name": "Duke", "must_include": {"plan": ["rabies"]}},
    ]}
    notes = [_note("Duke", plan="rabies"), _note("Patient 2", plan="nail trim")]

    assert FieldKeywordCoverage().evaluate(_ctx(notes, metadata)) == 1.0


def test_names_match_case_insensitively_and_within_a_longer_name():
    metadata = {"patients": [{"name": "Max", "must_include": {"plan": ["carprofen"]}}]}

    assert FieldKeywordCoverage().evaluate(_ctx([_note("max (dog)", plan="carprofen")], metadata)) == 1.0


def test_a_single_animal_case_grades_the_only_note_whatever_its_name():
    metadata = {"must_include": {"plan": ["rabies"]}}

    assert FieldKeywordCoverage().evaluate(_ctx([_note("Biscuit", plan="Rabies")], metadata)) == 1.0
    assert FieldKeywordCoverage().evaluate(_ctx([_note()], {})) == 1.0


# --- NoCrossContamination -------------------------------------------------------------------


def test_no_cross_contamination_passes_when_each_note_keeps_to_its_animal():
    assert NoCrossContamination().evaluate(_ctx([BELLA, MAX], TWO_DOGS)).value is True


def test_no_cross_contamination_fails_on_another_animals_finding_in_any_field():
    leaked = _note("Bella", assessment="Otitis externa", objective="also on CARPROFEN")

    result = NoCrossContamination().evaluate(_ctx([leaked, MAX], TWO_DOGS))

    assert result.value is False
    assert "Bella" in result.reason and "carprofen" in result.reason


def test_no_cross_contamination_ignores_animals_without_a_note():
    # A missing animal is PatientCount's failure, not contamination.
    assert NoCrossContamination().evaluate(_ctx([BELLA], TWO_DOGS)).value is True


# --- the cases themselves ------------------------------------------------------------------------


def test_multi_animal_cases_name_their_animals_and_what_each_must_not_contain():
    multi = [case for case in CASES if len(expected_patients(case.metadata)) > 1]

    assert len(multi) >= 3
    for case in multi:
        for patient in expected_patients(case.metadata):
            assert patient.get("must_include"), case.name
            assert patient.get("must_not_include"), case.name


def test_there_is_a_case_where_a_pet_is_only_mentioned():
    assert any(case.metadata.get("category") == "pet_mentioned_not_examined" for case in CASES)

# --- FieldKeywordCoverage: alternatives ------------------------------------------------------


def test_a_keyword_given_as_a_list_is_satisfied_by_any_of_its_alternatives():
    # Teaching the model abbreviations means a correct note may say "V x5-6" where the
    # case was written expecting "vomiting". Either spelling counts.
    metadata = {"must_include": {"subjective": [["vomiting", "V x", "V+"]]}}

    assert FieldKeywordCoverage().evaluate(_ctx([_note(subjective="V x5-6 since AM")], metadata)) == 1.0
    assert FieldKeywordCoverage().evaluate(_ctx([_note(subjective="Vomiting since AM")], metadata)) == 1.0


def test_a_list_keyword_misses_when_no_alternative_appears():
    metadata = {"must_include": {"subjective": [["vomiting", "V x", "V+"]]}}

    assert FieldKeywordCoverage().evaluate(_ctx([_note(subjective="Inappetent")], metadata)) == 0.0


def test_alternatives_count_once_however_many_of_them_match():
    # Two alternatives in one note is still one expectation met, not two.
    metadata = {"must_include": {"plan": [["BID", "twice daily"], "Metacam"]}}
    note = _note(plan="Metacam 1 tab PO BID (twice daily) x5d")

    assert FieldKeywordCoverage().evaluate(_ctx([note], metadata)) == 1.0


# --- AvoidsPhrases -----------------------------------------------------------------------


def test_avoids_phrases_passes_when_no_forbidden_phrase_appears():
    metadata = {"must_avoid": ["the owner reports", "on examination"]}

    clean = _note(subjective="V x3 since AM. Anorexic.")
    assert AvoidsPhrases().evaluate(_ctx([clean], metadata)).value == 1.0


def test_avoids_phrases_fails_case_insensitively_and_names_the_phrase_and_animal():
    metadata = {"must_avoid": ["the owner reports"]}
    wordy = _note("Bella", subjective="The Owner Reports vomiting since yesterday.")

    result = AvoidsPhrases().evaluate(_ctx([wordy], metadata))

    assert result.value < 1.0
    assert "the owner reports" in result.reason.lower()
    assert "Bella" in result.reason


def test_avoids_phrases_checks_every_field_and_every_animal():
    metadata = {"must_avoid": ["in summary"]}
    clean = _note("Bella")
    wordy = _note("Max", plan="In summary, recheck in two weeks.")

    result = AvoidsPhrases().evaluate(_ctx([clean, wordy], metadata))

    assert result.value < 1.0
    assert "Max" in result.reason


def test_avoids_phrases_labels_an_unnamed_animal_by_position():
    metadata = {"must_avoid": ["on examination"]}
    wordy = _note(objective="On examination the abdomen is soft.")

    assert "animal 1" in AvoidsPhrases().evaluate(_ctx([wordy], metadata)).reason


def test_a_case_with_nothing_to_avoid_trivially_passes():
    assert AvoidsPhrases().evaluate(_ctx([_note()], {})).value == 1.0
    assert AvoidsPhrases().evaluate(_ctx([], {"must_avoid": ["in summary"]})).value == 1.0


# --- the cases themselves: brevity expectations ---------------------------------------------


def test_every_case_forbids_the_prose_tells():
    # Amending all the cases by hand is easy to do incompletely; this catches the one
    # that got missed. "must_avoid" is whole-note, unlike per-animal "must_not_include".
    for case in CASES:
        assert case.metadata.get("must_avoid"), case.name


def test_there_are_cases_for_abbreviating_longhand_and_for_keeping_drug_names():
    names = {case.name for case in CASES}

    assert "abbreviates_dictated_longhand" in names
    assert "drug_names_survive_abbreviation" in names


def test_a_single_word_must_avoid_entry_matches_on_word_boundaries():
    # "her" must not fire on "other", and "his" must not fire on "this" -- but a bare
    # pronoun has to be caught wherever it sits, including at the start of a line.
    metadata = {"must_avoid": ["her", "his"]}

    clean = _note(subjective="Playing with other dog.\nThis AM, not weight bearing.")
    assert AvoidsPhrases().evaluate(_ctx([clean], metadata)).value == 1.0

    for text in ("Not using her left hind leg.", "her left ear is swollen.",
                 "Owner says\nHis appetite is down."):
        result = AvoidsPhrases().evaluate(_ctx([_note(subjective=text)], metadata))
        assert result.value < 1.0, text


def test_multi_word_must_avoid_entries_still_match_as_substrings():
    # Phrases keep the old behaviour, including mid-sentence.
    metadata = {"must_avoid": ["the owner reports"]}
    note = _note(subjective="Vomiting, and the owner reports anorexia.")

    assert AvoidsPhrases().evaluate(_ctx([note], metadata)).value < 1.0


def test_avoids_phrases_scores_the_fraction_of_forbidden_phrases_kept_out():
    # A score, not an assertion: the eval model writes "11 pounds" where the production
    # model does not, and that should be visible and tracked without gating the build.
    metadata = {"must_avoid": ["in summary", "on examination", "the owner reports", "appears"]}
    note = _note(subjective="In summary, appears bright.")

    result = AvoidsPhrases().evaluate(_ctx([note], metadata))

    assert result.value == 0.5
    assert isinstance(result.value, float)
