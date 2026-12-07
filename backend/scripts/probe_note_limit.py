"""Ask the live model server one eval case and report why it stopped generating.

`geriatric_feline_extended_half_hour_visit` -- the largest case at ~3200 tokens -- comes
back truncated at 221 characters, reproducibly. Whether that is a context ceiling or the
model ending the reply itself decides the fix, and the generator throws the response away
after extracting the text, so nothing logs it.

    OLLAMA_BASE_URL=https://your-tunnel.example.dev uv run python scripts/probe_note_limit.py
    uv run python scripts/probe_note_limit.py other_case_name

Reads `finish_reason` and `usage` off the reply:
  length -> it hit a cap, and OLLAMA_CONTEXT_LENGTH on the server is the fix
  stop   -> the model ended mid-string on its own, and a bigger window will not help
"""

import os
import sys

import httpx

from vet_soap_notetaker_backend.llm.evals.note_generation.cases import CASES
from vet_soap_notetaker_backend.llm.prompts import SOAP_SYSTEM_PROMPT

DEFAULT_CASE = "geriatric_feline_extended_half_hour_visit"
BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
MODEL = os.environ.get("OLLAMA_NOTE_MODEL", "gemma4:e4b")


def main() -> None:
    wanted = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_CASE
    cases = {case.name: case for case in CASES}
    if wanted not in cases:
        print(f"no such case: {wanted}\n\n" + "\n".join(sorted(cases)), file=sys.stderr)
        raise SystemExit(2)
    transcript = cases[wanted].inputs

    print(f"case:   {wanted}")
    print(f"model:  {MODEL}")
    print(f"prompt: ~{round(len(SOAP_SYSTEM_PROMPT) / 4)} tok system "
          f"+ ~{round(len(transcript) / 4)} tok transcript (rough len/4 estimate)")

    # Byte-for-byte what OllamaNoteGenerator.generate() sends.
    response = httpx.post(
        f"{BASE_URL}/v1/chat/completions",
        json={
            "model": MODEL,
            "response_format": {"type": "json_object"},
            "temperature": 0,
            "seed": 0,
            "messages": [
                {"role": "system", "content": SOAP_SYSTEM_PROMPT},
                {"role": "user", "content": transcript},
            ],
        },
        timeout=600,
    )
    response.raise_for_status()
    body = response.json()
    choice = body["choices"][0]
    reply = choice["message"]["content"]

    print(f"\nfinish_reason: {choice.get('finish_reason')!r}")
    print(f"usage:         {body.get('usage')}")
    print(f"reply:         {len(reply)} chars")
    print(f"\n{reply[:600]!r}")
    if choice.get("finish_reason") == "length":
        print("\n-> a cap. Raise OLLAMA_CONTEXT_LENGTH on the server and reload the model.")
    else:
        print("\n-> not a cap. The model ended the reply itself; a bigger window will not fix it.")


if __name__ == "__main__":
    main()
