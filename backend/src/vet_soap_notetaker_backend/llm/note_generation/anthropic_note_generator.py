import httpx

from vet_soap_notetaker_backend.config import BackendConfig
from vet_soap_notetaker_backend.llm.note_generation import NoteGenerator
from vet_soap_notetaker_backend.llm.note_generation.parsing import extract_reply_text, parse_soap_notes
from vet_soap_notetaker_backend.llm.prompts import SOAP_SYSTEM_PROMPT
from vet_soap_notetaker_backend.schemas import SoapNote

# Room for a full note per animal: a multi-animal reply cut off mid-JSON is a
# parsing failure.
MAX_OUTPUT_TOKENS = 4096


class AnthropicNoteGenerator(NoteGenerator):
    provider_name = "anthropic"
    ENDPOINT = "https://api.anthropic.com/v1/messages"
    ANTHROPIC_VERSION = "2023-06-01"

    def __init__(self, api_key: str, model: str, timeout_seconds: float = 60):
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds

    @classmethod
    def from_config(cls, config: BackendConfig) -> "AnthropicNoteGenerator":
        return cls(api_key=config.anthropic_api_key, model=config.anthropic_note_model)

    def generate(self, transcript: str) -> list[SoapNote]:
        response = httpx.post(
            self.ENDPOINT,
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": self.ANTHROPIC_VERSION,
            },
            json={
                "model": self.model,
                "max_tokens": MAX_OUTPUT_TOKENS,
                # Greedy decoding, no sampling: the same transcript must always produce the
                # same note. Sampling made the note evals unrepeatable (f3734e2 scored 88%
                # and 64% on two runs of the same commit) and buys nothing when the job is
                # extracting facts that were dictated.
                # The Messages API has no seed parameter.
                "temperature": 0,
                "system": SOAP_SYSTEM_PROMPT,
                "messages": [{"role": "user", "content": transcript}],
            },
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        content = extract_reply_text(response, ("content", 0, "text"))
        return parse_soap_notes(content)
