from vet_soap_notetaker_backend.config import BackendConfig
from vet_soap_notetaker_backend.llm.http_retry import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT_SECONDS,
    post_with_retries,
)
from vet_soap_notetaker_backend.llm.note_generation import NoteGenerator
from vet_soap_notetaker_backend.llm.note_generation.parsing import extract_reply_text, parse_soap_notes
from vet_soap_notetaker_backend.llm.prompts import SOAP_SYSTEM_PROMPT
from vet_soap_notetaker_backend.schemas import SoapNote

ENDPOINT_TEMPLATE = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class GeminiNoteGenerator(NoteGenerator):
    provider_name = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ):
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries

    @classmethod
    def from_config(cls, config: BackendConfig) -> "GeminiNoteGenerator":
        return cls(api_key=config.gemini_api_key, model=config.gemini_note_model)

    def generate(self, transcript: str) -> list[SoapNote]:
        response = post_with_retries(
            url=ENDPOINT_TEMPLATE.format(model=self.model),
            # A header, not ?key=: httpx error text includes the full URL.
            headers={"x-goog-api-key": self.api_key},
            json={
                "system_instruction": {"parts": [{"text": SOAP_SYSTEM_PROMPT}]},
                "contents": [{"parts": [{"text": transcript}]}],
                # Greedy decoding, no sampling: the same transcript must always produce the
                # same note. Sampling made the note evals unrepeatable (f3734e2 scored 88%
                # and 64% on two runs of the same commit) and buys nothing when the job is
                # extracting facts that were dictated.
                # generateContent has no seed parameter.
                "generationConfig": {
                    "response_mime_type": "application/json",
                    "temperature": 0,
                },
            },
            timeout=self.timeout_seconds,
            max_retries=self.max_retries,
        )
        content = extract_reply_text(response, ("candidates", 0, "content", "parts", 0, "text"))
        return parse_soap_notes(content)
