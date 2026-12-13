"""Print the same transcripts' SOAP notes under the committed prompt and the current one.

The point of the concise-notes work is a judgement call -- does each clause earn its place,
could a vet tech read the note once and understand the visit -- so there is no assertion to
make here. This just puts the two versions side by side for a human to read.

Like llm/evals/, it makes real provider calls, so it isn't picked up by `pytest`
(testpaths=["tests"]). It needs whichever key its provider wants:

    VETSCRIBE_NOTE_PROVIDER=gemini GEMINI_API_KEY=... uv run python scripts/compare_note_styles.py
    VETSCRIBE_NOTE_PROVIDER=ollama OLLAMA_BASE_URL=https://tunnel.example.dev \\
      uv run python scripts/compare_note_styles.py

"Before" is the prompt as of a git ref (--ref, default origin/main), read straight out of git
rather than kept as a copy here, so this can't drift from what is actually committed. Each
provider module looks SOAP_SYSTEM_PROMPT up as a module global when it builds a request, so
swapping that attribute is enough to switch prompts between the two calls.

    --case NAME     a case from llm/evals/note_generation/cases.py; repeatable
    --ref REF       the git ref to compare against (default origin/main)
    --only new|old  run just one side
"""

import argparse
import subprocess
import sys
import textwrap

from vet_soap_notetaker_backend.config import BackendConfig
from vet_soap_notetaker_backend.llm.evals.note_generation.cases import CASES
from vet_soap_notetaker_backend.llm.note_generation import get_note_generator
from vet_soap_notetaker_backend.llm.note_generation.parsing import NoteParsingError
from vet_soap_notetaker_backend.schemas import SoapNote

SOAP_FIELDS = ("subjective", "objective", "assessment", "plan")

DEFAULT_CASES = (
    "acute_gi_illness",
    "routine_wellness_exam",
    "geriatric_feline_hyperthyroid_ckd",
    "sig_dosing_lasa_differentiation",
)

PROMPT_PATH = "backend/src/vet_soap_notetaker_backend/llm/prompts.py"

# Content that exists only in the prompt's style exemplar. If one of these turns up in a note
# whose transcript never mentioned it, the model is copying the example's clinical content
# instead of just its register -- the one real risk of including a real chart in the prompt.
EXEMPLAR_TERMS = ("metacam", "gabapentin", "stifle", "hematoma", "cranial drawer", "acl")


def committed_prompt(ref: str) -> str:
    """SOAP_SYSTEM_PROMPT as of ``ref``, read out of git."""
    source = subprocess.run(
        ["git", "show", f"{ref}:{PROMPT_PATH}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    namespace: dict = {}
    exec(compile(source, f"{ref}:{PROMPT_PATH}", "exec"), namespace)
    return namespace["SOAP_SYSTEM_PROMPT"]


def generate_with(generator, prompt: str, transcript: str) -> list[SoapNote]:
    module = sys.modules[type(generator).__module__]
    previous = module.SOAP_SYSTEM_PROMPT
    module.SOAP_SYSTEM_PROMPT = prompt
    try:
        return generator.generate(transcript)
    finally:
        module.SOAP_SYSTEM_PROMPT = previous


def leaked_terms(notes: list[SoapNote], transcript: str) -> list[str]:
    said = transcript.lower()
    written = " ".join(
        getattr(note, field) for note in notes for field in SOAP_FIELDS
    ).lower()
    return [term for term in EXEMPLAR_TERMS if term in written and term not in said]


def show_generated(label: str, generator, prompt: str, transcript: str) -> None:
    """One side of the comparison, or why it has nothing to show.

    A reply the parser refuses is a real and interesting outcome here -- a prompt that makes
    the model answer {"patients": []} is exactly the kind of thing this script is used to
    diagnose -- so it must not take the other side of the comparison down with it.
    """
    try:
        notes = generate_with(generator, prompt, transcript)
    except NoteParsingError as exc:
        print(f"\n=== {label} " + "=" * max(0, 60 - len(label)))
        # The message only. raw_text is the reply itself and is the eval runner's to read,
        # nobody else's -- see NoteParsingError.
        print(f"\n  !! NO NOTES: {type(exc).__name__}: {exc}")
        return
    show(label, notes, transcript)


def show(label: str, notes: list[SoapNote], transcript: str) -> None:
    total = 0
    print(f"\n=== {label} " + "=" * max(0, 60 - len(label)))
    for note in notes:
        print(f"\n  [{note.patient_name or 'unnamed'}]")
        for field in SOAP_FIELDS:
            text = getattr(note, field)
            words = len(text.split())
            total += words
            print(f"    {field.upper():<11} ({words:>3} words)")
            for line in textwrap.wrap(text, width=84):
                print(f"      {line}")
    print(f"\n  {len(notes)} note(s), {total} words total")
    leaks = leaked_terms(notes, transcript)
    if leaks:
        print(f"  !! EXEMPLAR CONTENT LEAKED (absent from the transcript): {', '.join(leaks)}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", action="append", dest="cases", metavar="NAME")
    parser.add_argument("--ref", default="origin/main")
    parser.add_argument("--only", choices=("new", "old"))
    args = parser.parse_args()

    by_name = {case.name: case for case in CASES}
    wanted = args.cases or list(DEFAULT_CASES)
    unknown = [name for name in wanted if name not in by_name]
    if unknown:
        parser.error(f"unknown case(s): {', '.join(unknown)}\nhave: {', '.join(sorted(by_name))}")

    config = BackendConfig.from_env()
    generator = get_note_generator(config)
    old_prompt = None if args.only == "new" else committed_prompt(args.ref)

    for name in wanted:
        transcript = by_name[name].inputs
        print("\n" + "#" * 78)
        print(f"# {name}  ({config.note_provider})")
        print("#" * 78)
        if args.only != "new":
            show_generated(f"BEFORE ({args.ref})", generator, old_prompt, transcript)
        if args.only != "old":
            from vet_soap_notetaker_backend.llm.prompts import SOAP_SYSTEM_PROMPT

            show_generated("AFTER (working tree)", generator, SOAP_SYSTEM_PROMPT, transcript)


if __name__ == "__main__":
    main()
