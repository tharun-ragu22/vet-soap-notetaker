"""Evals for NoteGenerator.generate() against a range of example transcripts (see cases.py),
run for real against a live Ollama-compatible endpoint rather than mocked HTTP.

Unlike tests/, this makes real network calls and depends on an external model server being
up, so it isn't picked up by `pytest` (testpaths=["tests"]); it's instead run as its own
`backend-evals` CI job (see .github/workflows/ci.yml), or manually:

    OLLAMA_BASE_URL=https://your-tunnel.example.dev OLLAMA_NOTE_MODEL=gemma4:e4b \
      uv run python -m vet_soap_notetaker_backend.llm.evals.note_generation.run

Falls back to http://localhost:11434 / gemma4:e4b (BackendConfig's own defaults) if the env
vars aren't set. The same model doubles as the LLMJudge evaluator, so the whole run needs
no paid API keys. Cases run one at a time (Ollama serializes generation per model anyway)
with a generous OLLAMA_EVAL_TIMEOUT_SECONDS (default 300s) to cover slow CPU-only inference.
generate() returns one note per animal, and the whole list is graded. A case counts as
passing only if it didn't error and every assertion (PatientCount, HasAllSoapFields,
NoCrossContamination, LLMJudge) is true -- FieldKeywordCoverage and AvoidsPhrases are scores
rather than assertions, reported and averaged but not gating; exits non-zero unless at least REQUIRED_PASS_RATE of cases pass,
tolerating some flakiness from a small local model rather than requiring a perfect run.
"""

import asyncio
import os
import sys

from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_evals import Dataset
from pydantic_evals.evaluators import LLMJudge

from vet_soap_notetaker_backend.llm.evals.note_generation.cases import CASES
from vet_soap_notetaker_backend.llm.evals.note_generation.evaluators import (
    AvoidsPhrases,
    FieldKeywordCoverage,
    HasAllSoapFields,
    NoCrossContamination,
    PatientCount,
)
from vet_soap_notetaker_backend.llm.note_generation.ollama_note_generator import OllamaNoteGenerator
from vet_soap_notetaker_backend.schemas import SoapNote

OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434")
OLLAMA_NOTE_MODEL = os.environ.get("OLLAMA_NOTE_MODEL", "gemma4:e4b")

# Ollama serializes generation per model by default (one request at a time), so a request
# queued behind another isn't actually slow, it's just waiting — this needs to be generous
# enough to cover CPU-only inference (e.g. CI runners with no GPU), not just genuine latency.
OLLAMA_EVAL_TIMEOUT_SECONDS = float(os.environ.get("OLLAMA_EVAL_TIMEOUT_SECONDS", "300"))

REQUIRED_PASS_RATE = 0.7

JUDGE_RUBRIC = (
    "The output is a list of SOAP notes (subjective/objective/assessment/plan), generated "
    "from the veterinary exam-room transcript given as input, with one note for each animal "
    "that was examined or that was given findings, a diagnosis or a plan of its own. An "
    "animal referred to only in passing gets NO note, and its absence is correct: that "
    "includes a pet at home, one the owner says is fine, and one whose existing diet or "
    "medication is mentioned without it being seen. Each note is filed in that animal's own "
    "medical record. "
    "Judge whether each note: "
    "(1) only includes clinically relevant facts actually present in the transcript, with no "
    "invented vitals, diagnoses, medications, or owner statements; "
    "(2) places each fact in the clinically correct SOAP section; "
    "(3) writes 'Not discussed' (or equivalent) for any section the transcript truly has no "
    "information for, rather than fabricating content to fill it. A transcript degraded by bad "
    "audio legitimately leaves sections with nothing in them: treat 'Not discussed' as correct "
    "there, and never read transcription noise ('can't really hear', '[inaudible]', '[static]') "
    "as a clinical finding about the patient; "
    "(4) ignores clinically irrelevant chit-chat (scheduling, weather, small talk) rather than "
    "including it in the note; "
    "(5) holds only its own animal's findings, diagnoses and medications, never another "
    "animal's (content the transcript says applies to every animal belongs in each of their "
    "notes); "
    "(6) is written as brief clinical shorthand a vet tech could understand at a glance: every "
    "clause carries information not already stated elsewhere in the note, sentence fragments "
    "and standard veterinary abbreviations are expected and correct rather than a fault, each "
    "distinct idea sits on its own line rather than running together as a paragraph, and "
    "there is no preamble, hedging, narration of the conversation or closing summary. "
    "Four things are deliberately left out of these notes and MUST NOT be counted as missing, "
    "incomplete or a loss of information, because the practice software displays them beside "
    "the note: (a) the patient's weight, temperature, heart rate and respiratory rate -- the "
    "numbers themselves, even when the veterinarian read them out or called them abnormal, "
    "though a remark they made about one ('Temp elevated', 'weight down from six months ago') "
    "does belong in the note; (b) the patient's signalment -- species, breed, age, sex, neuter "
    "status, colour -- unless the veterinarian reasoned from it; (c) the patient's name inside "
    "the note body; (d) pronouns for the patient, so a note that omits 'he' or 'her' and "
    "simply states the finding is correct. Every OTHER finding, laboratory or diagnostic "
    "result, drug, dose, strength, route, frequency and instruction that was discussed must "
    "still be present, written exactly as dictated."
)


def build_dataset() -> Dataset[str, list[SoapNote], dict]:
    judge_model = OpenAIChatModel(
        OLLAMA_NOTE_MODEL,
        provider=OpenAIProvider(base_url=f"{OLLAMA_BASE_URL}/v1", api_key="ollama"),
    )
    return Dataset[str, list[SoapNote], dict](
        name="note_generator",
        cases=CASES,
        evaluators=[
            PatientCount(),
            HasAllSoapFields(),
            FieldKeywordCoverage(),
            NoCrossContamination(),
            AvoidsPhrases(),
            LLMJudge(rubric=JUDGE_RUBRIC, model=judge_model, include_input=True),
        ],
    )


async def generate_notes(transcript: str) -> list[SoapNote]:
    generator = OllamaNoteGenerator(
        base_url=OLLAMA_BASE_URL, model=OLLAMA_NOTE_MODEL, timeout_seconds=OLLAMA_EVAL_TIMEOUT_SECONDS
    )
    return await asyncio.to_thread(generator.generate, transcript)


def main() -> None:
    dataset = build_dataset()
    # max_concurrency=1: Ollama serializes generation per model server-side, so running
    # cases "concurrently" just queues them behind each other and burns each queued
    # request's client-side timeout while it waits, not while it's actually generating.
    report = dataset.evaluate_sync(generate_notes, max_concurrency=1)
    report.print(include_input=False, include_output=True, include_durations=True)

    total_cases = len(report.cases) + len(report.failures)
    passed_cases = [
        case for case in report.cases if all(result.value for result in case.assertions.values())
    ]
    pass_rate = len(passed_cases) / total_cases if total_cases else 1.0

    for failure in report.failures:
        print(f"CASE ERRORED: {failure.name}: {failure.error_message}", file=sys.stderr)
    for case in report.cases:
        failed = [(name, result) for name, result in case.assertions.items() if not result.value]
        if failed:
            # The reason, not just the evaluator name: a run takes over an hour, so a
            # failure that doesn't say which phrase or which count tripped it costs a
            # whole cycle to diagnose.
            print(f"CASE FAILED: {case.name}", file=sys.stderr)
            for name, result in failed:
                reason = getattr(result, "reason", None)
                print(f"    {name}: {reason or '(no reason given)'}", file=sys.stderr)

    # Scores don't gate the run, so a dropped score would otherwise be invisible outside the
    # table. AvoidsPhrases is the one that names what it caught, and that is the whole point
    # of it: a vitals figure or a pronoun that got through should be readable in the log even
    # though it no longer fails the build.
    for case in report.cases:
        for name, result in case.scores.items():
            reason = getattr(result, "reason", None)
            if reason and isinstance(result.value, (int, float)) and result.value < 1.0:
                print(f"SCORE {result.value:.2f} {case.name}: {name}: {reason}", file=sys.stderr)

    print(
        f"Pass rate: {len(passed_cases)}/{total_cases} ({pass_rate:.1%}), "
        f"required {REQUIRED_PASS_RATE:.0%}"
    )
    if pass_rate < REQUIRED_PASS_RATE:
        sys.exit(1)


if __name__ == "__main__":
    main()
