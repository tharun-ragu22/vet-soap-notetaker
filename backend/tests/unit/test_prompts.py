from vet_soap_notetaker_backend.llm.prompts import SOAP_SYSTEM_PROMPT


def test_prompt_asks_for_a_patients_array_of_soap_notes():
    assert '"patients"' in SOAP_SYSTEM_PROMPT
    for field in ("patient_name", "subjective", "objective", "assessment", "plan"):
        assert f'"{field}"' in SOAP_SYSTEM_PROMPT


def test_prompt_asks_for_one_note_per_animal_examined():
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "one entry per animal" in prompt
    # An animal that's only mentioned (not examined or discussed clinically)
    # must not get its own note.
    assert "only mentioned" in prompt


def test_prompt_repeats_shared_content_in_every_note():
    # Each note lands in its own AVImark chart, so it must stand alone.
    assert "repeat" in SOAP_SYSTEM_PROMPT.lower()


def test_prompt_prefers_one_note_when_unsure():
    assert "if unsure" in SOAP_SYSTEM_PROMPT.lower()


def test_prompt_exempts_drug_names_and_doses_from_abbreviation():
    # Terseness must never reach the prescription: look-alike/sound-alike drug names and
    # dosing denominators are where a shortened note could hurt a patient.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "never abbreviate" in prompt
    for exact in ("drug name", "dose", "route", "frequency"):
        assert exact in prompt


def test_prompt_marks_the_example_note_as_style_only():
    # The exemplar is a real chart. Without the label the model copies its drugs and
    # diagnoses into unrelated notes.
    assert "style only" in SOAP_SYSTEM_PROMPT.lower()


def test_prompt_forbids_translating_what_was_said_into_clinical_terminology():
    # Brevity is not a licence to reinterpret: "hasn't touched his food" is not
    # "anorexia", and naming a syndrome the vet didn't name is a conclusion.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "do not translate" in prompt
    assert "clinical terminology" in prompt


def test_prompt_keeps_the_vets_clinical_uncertainty():
    # "No hedging" made the model turn "strongly suggest hyperthyroidism" into a flat
    # diagnosis. Stripping the vet's uncertainty is a conclusion, not brevity.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "uncertainty" in prompt
    assert "strongly suggest" in prompt


def test_prompt_only_abbreviates_what_was_actually_said():
    # The model wrote BAR from "he's looking good" -- a status nobody stated.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "only abbreviate" in prompt
    assert "looking good" in prompt


def test_prompt_leaves_the_patients_signalment_out_of_the_note():
    # AVImark's patient profile already holds age, breed, sex and species, and the note is
    # filed inside that profile -- restating it is the same redundancy as the patient name.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "signalment" in prompt
    assert "breed" in prompt


def test_prompt_leaves_routine_vitals_out_of_the_objective():
    # AVImark's patient window shows all four beside the note. This started as a rule with
    # four exceptions for "a vital doing work", and the model used them to keep everything --
    # so it is now absolute, and the test holds it that way.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "patient window" in prompt
    assert "never write a weight, temperature, heart rate or respiratory rate" in prompt
    assert "dosing weight" not in prompt


def test_the_keep_every_measurement_rule_exempts_routine_vitals():
    # "Every finding, measurement ... stays in the note" overrode the vitals rule outright:
    # a temperature is a measurement that was discussed, so the model kept all of them.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "except the routine vitals" in prompt


def test_prompt_puts_each_idea_on_its_own_line():
    # The vet's chart reads as one idea per line, not a wall of prose.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "one idea per line" in prompt
    assert "no bullet" in prompt


def test_prompt_ends_every_line_with_a_period():
    # Fragments still need terminal punctuation: the period marks where a thought ends.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "end every line with a period" in prompt


def test_prompt_drops_pronouns_for_the_patient():
    # The note is filed in that animal's own record, so "Give him SQ fluids" is two words
    # longer than "Start SQ fluids" and says nothing more.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "never use a pronoun for the patient" in prompt


def test_prompt_asks_for_escaped_newlines_in_the_json():
    # One idea per line makes every field a multi-line string. A real newline inside a
    # JSON string is invalid JSON and loses the whole note.
    assert "\\n" in SOAP_SYSTEM_PROMPT
    assert "invalid json" in SOAP_SYSTEM_PROMPT.lower()


def test_prompt_forbids_inventing_a_comment_about_a_vital():
    # Told to drop the number and keep the vet's comment, the model invented a comment
    # where there was none: "temp is 101.5" (normal, no remark) became "Temp elevated."
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "never supply a characterisation of your own" in prompt


def test_the_judge_rubric_knows_what_the_note_deliberately_omits():
    # The rubric said "brevity must never cost information" with no carve-out, so the judge
    # failed notes for obeying the vitals rule -- "fails to include his specific weight of
    # 48 pounds". A grader that contradicts the prompt costs a 90-minute CI cycle.
    from vet_soap_notetaker_backend.llm.evals.note_generation.run import JUDGE_RUBRIC

    rubric = JUDGE_RUBRIC.lower()
    assert "weight, temperature, heart rate" in rubric
    assert "signalment" in rubric
    assert "must not be counted as missing" in rubric


def test_prompt_keeps_comparison_values_and_cautions():
    # Brevity dropped "improved from 520 last time" (a prior lab result) and "Do not
    # confuse it with Keppra" (a look-alike-drug warning). Both must survive.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "previous or comparison value" in prompt
    assert "caution" in prompt


def test_the_no_duplication_rule_is_scoped_to_one_animals_note():
    # "Every clause must add something not already in the note" was being applied across
    # animals: a shared plan item ("Both get Simparica") appeared in one dog's note only.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "within one animal's note" in prompt


def test_prompt_keeps_interpretations_out_of_objective():
    # "Otitis externa." showed up in Objective as well as Assessment.
    assert "never goes in objective" in SOAP_SYSTEM_PROMPT.lower()


def test_prompt_abbreviates_findings_rather_than_deleting_them():
    # Lost "obvious deformity of the right hind leg", "breathing rapid and shallow", the
    # whole report of which GI signs were denied, and "up two pounds from last year".
    # (The illustrations in the prompt are deliberately all positive findings now -- see
    # test_prompt_forbids_a_denial_the_transcript_never_made for why.)
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "shorten it, never drop it" in prompt
    assert "not a vitals reading" in prompt


def test_the_if_unsure_escape_cannot_drop_an_examined_animal():
    # named_dog_and_unnamed_cat returned one note for two animals, and passes on main.
    assert "never an animal that was examined" in SOAP_SYSTEM_PROMPT.lower()


def test_the_judge_rubric_does_not_read_the_patient_name_field_as_a_violation():
    # routine_wellness_exam failed with "includes the patient's name ('Biscuit') in the note
    # structure, which is explicitly forbidden by point (c)". The name is only kept out of the
    # four section bodies; the patient_name field is required by SoapNote.
    from vet_soap_notetaker_backend.llm.evals.note_generation.run import JUDGE_RUBRIC

    rubric = JUDGE_RUBRIC.lower()
    assert "patient_name" in rubric
    assert "required" in rubric


def test_the_judge_rubric_agrees_with_the_prompt_on_treatment_given_today():
    # emergency_trauma failed because the LRS bolus and the PCV/TS draw were in Objective --
    # which is exactly where the prompt puts treatment already given. Prompt and rubric have
    # to state the same convention or the judge fails correct notes.
    from vet_soap_notetaker_backend.llm.evals.note_generation.run import JUDGE_RUBRIC

    assert "already given today" in SOAP_SYSTEM_PROMPT.lower()
    assert "already given today" in JUDGE_RUBRIC.lower()


def test_prompt_forbids_a_denial_the_transcript_never_made():
    # "No c/s/v/d." came back in Subjective for the acute_gi_illness patient -- the one
    # brought in vomiting five or six times with diarrhea this morning, in a note whose
    # Assessment says gastroenteritis. The prompt had plenty about not inventing positives
    # and nothing about inventing a negative, and a denial is a claim about the patient
    # exactly as strong as a finding.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "never write a negative finding the transcript does not state" in prompt


def test_prompt_only_abbreviates_the_signs_actually_denied():
    # c/s/v/d denies four signs at once, so it belongs with BAR/QAR/ADR/WNL/NSF in the
    # status-claim guard: write it only when the transcript states that status, and when
    # only some of the four were asked about, only those.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "wnl, nsf and c/s/v/d are claims" in prompt
    assert "only the signs the veterinarian actually denied" in prompt


def test_the_judge_rubric_counts_an_invented_denial_as_fabrication():
    # The rubric's point (1) said "no invented vitals, diagnoses, medications, or owner
    # statements" and the judge wasn't reading a fabricated denial as one of those. Prompt
    # and rubric have to agree or the judge scores the defect as correct brevity.
    from vet_soap_notetaker_backend.llm.evals.note_generation.run import JUDGE_RUBRIC

    assert "denial" in JUDGE_RUBRIC.lower()


def test_prompt_requires_a_note_even_when_no_animal_is_mentioned():
    # lasa_drug_leukeran_short is a dispensing instruction and nothing else -- no name, no
    # species, no pronoun, no exam -- and the model answered {"patients": []}, which the
    # parser refuses ("model response has no patients"), losing the whole dictation. Every
    # rule in "Which animals get a note" was about which animals qualify, and the one escape
    # hatch is written for the second animal, so there was no floor. The patient is whoever's
    # chart is open: a missing name is not a missing patient.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "always at least one entry" in prompt
    assert "never an empty list" in prompt


def test_the_judge_rubric_accepts_a_note_with_no_patient_name():
    # The rubric's patient_name sentence only covered a name being present, and it tells the
    # judge an absent note can be correct -- so a correct nameless note (null name, three
    # sections reading "Not discussed") was open to being scored as a defect.
    from vet_soap_notetaker_backend.llm.evals.note_generation.run import JUDGE_RUBRIC

    assert "never stated one" in JUDGE_RUBRIC.lower()


def test_prompt_requires_the_abbreviation_not_the_long_form():
    # The vet saw notes spelling out "bright, alert and responsive" and "mucous membranes"
    # after dictating them in full. The mandate was one clause that pivoted straight into
    # its own caveat ("Use these even when the transcript says the words in full, but only
    # abbreviate something that was actually said"), so the section read as a glossary
    # among four sentences of restriction. Every other rule the model keeps is phrased as
    # a hard rule; this one has to be too.
    prompt = SOAP_SYSTEM_PROMPT.lower()
    assert "the long form in the note is an error" in prompt
    assert "never the words" in prompt


def test_prompt_lists_abbreviations_longhand_first():
    # The list read "BAR bright/alert/responsive" -- short form first, i.e. a decoder.
    # Nothing in that direction says that meeting "mucous membranes" in the transcript
    # obliges "MM". The trigger the model sees belongs on the left.
    prompt = SOAP_SYSTEM_PROMPT
    for longhand, short in (
        ("bright, alert", "BAR"),
        ("mucous membranes", "MM"),
        ("capillary refill time", "CRT"),
        ("within normal limits", "WNL"),
        ("no significant findings", "NSF"),
        ("body condition score", "BCS"),
    ):
        assert longhand in prompt.lower(), longhand
        assert prompt.lower().index(longhand) < prompt.index(f"-> {short}"), longhand
