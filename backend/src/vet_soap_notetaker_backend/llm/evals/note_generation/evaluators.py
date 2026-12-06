"""Evaluators for NoteGenerator.generate(), whose output is one SoapNote per animal.

A case's metadata describes the animals it expects. A single-animal case can give its
expectations at the top level ({"must_include": {...}}); a multi-animal case lists them under
"patients", each with an optional "name" (as stated in the transcript; omit for an unnamed
animal), "must_include" (SoapNote field -> substrings that field must contain) and
"must_not_include" (substrings -- another animal's findings -- that must appear nowhere in
this animal's note). Notes are matched to animals by name, then unnamed animals take the
remaining notes in order.

A "must_include" keyword may be a *list* instead of a string, meaning "any of these counts":
the notes are written in clinical shorthand, so a correct note may say "V x5-6" where the case
was written expecting "vomiting", and either spelling should score the hit.

A case's top-level "must_avoid" lists phrases that must appear in *no* animal's note, checked
by AvoidsPhrases. It's for the prose tells a terse clinical note shouldn't contain ("the owner
reports", "on examination") and is deliberately separate from the per-animal
"must_not_include", which is about one animal's findings leaking into another's note.
"""

import re
from dataclasses import dataclass

from pydantic_evals.evaluators import EvaluationReason, Evaluator, EvaluatorContext

from vet_soap_notetaker_backend.schemas import SoapNote

SOAP_FIELDS = ("subjective", "objective", "assessment", "plan")

Notes = list[SoapNote]


def expected_patients(metadata: dict | None) -> list[dict]:
    metadata = metadata or {}
    if "patients" in metadata:
        return metadata["patients"]
    if "must_include" in metadata:
        return [{"must_include": metadata["must_include"]}]
    return [{}]


def _match(patients: list[dict], notes: Notes) -> list[SoapNote | None]:
    """The note for each expected animal, in ``patients`` order (None if it has none)."""
    if len(patients) == 1 and len(notes) == 1:
        # One animal, one note: it's that animal's, whatever the model named it.
        return [notes[0]]
    remaining = list(notes)
    matched: list[SoapNote | None] = [None] * len(patients)
    for index, patient in enumerate(patients):
        name = (patient.get("name") or "").lower()
        if not name:
            continue
        for note in remaining:
            if name in (note.patient_name or "").lower():
                matched[index] = note
                remaining.remove(note)
                break
    for index, patient in enumerate(patients):
        if not patient.get("name") and remaining:
            matched[index] = remaining.pop(0)
    return matched


def _text(note: SoapNote) -> str:
    return " ".join(getattr(note, field) for field in SOAP_FIELDS).lower()


def _alternatives(keyword) -> list[str]:
    """One must_include entry as the list of spellings that satisfy it."""
    return [keyword] if isinstance(keyword, str) else list(keyword)


def _label(note: SoapNote, position: int) -> str:
    return note.patient_name or f"animal {position}"


def _contains_phrase(text: str, phrase: str) -> bool:
    """Whether ``text`` uses ``phrase``.

    A single word is matched on word boundaries, so forbidding "her" doesn't fire on
    "other" and "his" doesn't fire on "this". Anything with a space in it is matched as a
    plain substring, which is what the prose tells ("the owner reports") need.
    """
    if " " in phrase.strip():
        return phrase.lower() in text
    return re.search(rf"\b{re.escape(phrase.strip().lower())}\b", text) is not None


@dataclass
class PatientCount(Evaluator[str, Notes, dict]):
    """Fails unless generate() returned exactly one note per animal the case expects."""

    def evaluate(self, ctx: EvaluatorContext[str, Notes, dict]) -> EvaluationReason:
        expected = len(expected_patients(ctx.metadata))
        actual = len(ctx.output)
        return EvaluationReason(
            value=actual == expected, reason=f"expected {expected} note(s), got {actual}"
        )


@dataclass
class HasAllSoapFields(Evaluator[str, Notes, dict]):
    """Fails if there are no notes, or any note has a blank SOAP field."""

    def evaluate(self, ctx: EvaluatorContext[str, Notes, dict]) -> bool:
        return bool(ctx.output) and all(
            getattr(note, field).strip() for note in ctx.output for field in SOAP_FIELDS
        )


@dataclass
class FieldKeywordCoverage(Evaluator[str, Notes, dict]):
    """Fraction of every animal's must_include keywords found (case-insensitively) in the
    matching field of *that animal's* note. An animal with no note scores all misses.
    A keyword given as a list of alternatives counts as one expectation, met by any of them.
    Cases with no must_include entries trivially score 1.0."""

    def evaluate(self, ctx: EvaluatorContext[str, Notes, dict]) -> float:
        patients = expected_patients(ctx.metadata)
        total = hits = 0
        for patient, note in zip(patients, _match(patients, ctx.output)):
            for field, keywords in (patient.get("must_include") or {}).items():
                value = getattr(note, field).lower() if note is not None else ""
                for keyword in keywords:
                    total += 1
                    hits += any(alt.lower() in value for alt in _alternatives(keyword))
        return hits / total if total else 1.0


@dataclass
class NoCrossContamination(Evaluator[str, Notes, dict]):
    """Fails if any animal's note contains one of its must_not_include terms (another
    animal's findings or medications), in any field."""

    def evaluate(self, ctx: EvaluatorContext[str, Notes, dict]) -> EvaluationReason:
        patients = expected_patients(ctx.metadata)
        leaks = []
        for position, (patient, note) in enumerate(zip(patients, _match(patients, ctx.output)), 1):
            if note is None:
                continue
            text = _text(note)
            label = patient.get("name") or f"animal {position}"
            leaks += [
                f"{label}: {term}" for term in patient.get("must_not_include") or []
                if term.lower() in text
            ]
        return EvaluationReason(
            value=not leaks, reason="; ".join(leaks) or "no animal's note holds another's findings"
        )


@dataclass
class AvoidsPhrases(Evaluator[str, Notes, dict]):
    """Fraction of the case's top-level ``must_avoid`` phrases that appear in no note.

    These are the prose tells of a note not written as clinical shorthand ("the owner
    reports", "on examination"), the patient pronouns, and the vitals figures the note is
    meant to leave to AVImark's patient window. They are the mechanically checkable half of
    "every clause is there for a reason"; the judgement half is the LLMJudge rubric, since no
    substring check can tell whether a clause earned its place.

    Deliberately a **score, not an assertion**. These phrases encode rules the production
    model follows and the small local model used for evals does not -- it keeps writing "11
    pounds" and "Fluffy: 220" however the prompt is worded. As an assertion it gated the
    build on the eval model's instruction-following rather than on the code; as a score the
    violations stay in the report, named, and in the run's average.
    """

    def evaluate(self, ctx: EvaluatorContext[str, Notes, dict]) -> EvaluationReason:
        phrases = (ctx.metadata or {}).get("must_avoid") or []
        if not phrases or not ctx.output:
            return EvaluationReason(value=1.0, reason="nothing to avoid")
        found = [
            (phrase, f"{_label(note, position)}: {phrase}")
            for position, note in enumerate(ctx.output, 1)
            for phrase in phrases
            if _contains_phrase(_text(note), phrase)
        ]
        used = {phrase for phrase, _ in found}
        score = (len(phrases) - len(used)) / len(phrases)
        return EvaluationReason(
            value=float(score),
            reason="; ".join(label for _, label in found) or "no note uses the forbidden phrasing",
        )
