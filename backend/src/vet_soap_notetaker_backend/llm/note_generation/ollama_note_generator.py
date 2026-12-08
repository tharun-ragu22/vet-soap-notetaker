import httpx

from vet_soap_notetaker_backend.config import BackendConfig
from vet_soap_notetaker_backend.llm.note_generation import NoteGenerator
from vet_soap_notetaker_backend.llm.note_generation.parsing import extract_reply_text, parse_soap_notes
from vet_soap_notetaker_backend.llm.prompts import SOAP_SYSTEM_PROMPT
from vet_soap_notetaker_backend.schemas import SoapNote


class OllamaNoteGenerator(NoteGenerator):
    provider_name = "ollama"

    def __init__(self, base_url: str, model: str, timeout_seconds: float = 120):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds

    @classmethod
    def from_config(cls, config: BackendConfig) -> "OllamaNoteGenerator":
        return cls(base_url=config.ollama_base_url, model=config.ollama_note_model)

    def generate(self, transcript: str) -> list[SoapNote]:
        response = httpx.post(
            f"{self.base_url}/v1/chat/completions",
            json={
                "model": self.model,
                "response_format": {"type": "json_object"},
                # Greedy decoding, no sampling: the same transcript must always produce the
                # same note. Sampling made the note evals unrepeatable (f3734e2 scored 88%
                # and 64% on two runs of the same commit) and buys nothing when the job is
                # extracting facts that were dictated.
                "temperature": 0,
                "seed": 0,
                "messages": [
                    {"role": "system", "content": SOAP_SYSTEM_PROMPT},
                    {"role": "user", "content": transcript},
                ],
            },
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        content = extract_reply_text(response, ("choices", 0, "message", "content"))
        return parse_soap_notes(content)
