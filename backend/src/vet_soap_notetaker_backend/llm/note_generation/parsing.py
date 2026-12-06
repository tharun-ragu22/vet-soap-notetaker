import json

from vet_soap_notetaker_backend.schemas import SoapNote

_SOAP_FIELDS = ("subjective", "objective", "assessment", "plan")


class NoteParsingError(Exception):
    """A model reply that could not be turned into notes.

    ``raw_text`` holds the reply itself, for the eval runner to print while diagnosing a new
    malformation. It is an attribute only and deliberately **not** passed to
    ``Exception.__init__``: the reply is note text, and ``app.py`` logs provider failures as
    ``"%s: %s" % (type(exc).__name__, exc)`` into the backend log file, which is forwarded as
    ``diagnostic_log`` events. Anything reachable from ``str(exc)``, ``repr(exc)`` or ``args``
    leaks a patient's note, so nothing in production may read it either.
    """

    def __init__(self, message: str, *, raw_text: str | None = None):
        super().__init__(message)
        self.raw_text = raw_text


def parse_soap_notes(raw_text: str) -> list[SoapNote]:
    """Parse the model's reply into one SoapNote per patient, in the model's order.

    The reply is ``{"patients": [{patient_name, subjective, objective, assessment,
    plan}, ...]}``. A bare single-note object (a model that dropped the wrapper) is
    accepted as one patient, as is a bare top-level list of note objects, as are several
    JSON values printed one after another -- one object per animal instead of one wrapper
    around them all, which is what produced "Extra data: line 2 column 1". When there are
    several patients, unnamed ones are labelled "Patient N" by position so each note can be
    told apart; a lone unnamed patient stays unnamed (History labels it by date).
    """
    try:
        return _parse(raw_text)
    except NoteParsingError as exc:
        # One place to attach it, so no raise site can forget. See NoteParsingError.
        if exc.raw_text is None:
            exc.raw_text = raw_text
        raise


def _parse(raw_text: str) -> list[SoapNote]:
    text = raw_text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[len("json") :]
        text = text.strip()

    entries: list = []
    for value in _decode_values(text):
        if isinstance(value, dict):
            found = value["patients"] if "patients" in value else [value]
            if not isinstance(found, list):
                raise NoteParsingError("model response 'patients' is not a list")
            entries.extend(found)
        elif isinstance(value, list):
            entries.extend(value)
        else:
            raise NoteParsingError("model response is not a JSON object")
    if not entries:
        raise NoteParsingError("model response has no patients")

    notes = [_parse_patient(entry) for entry in entries]
    if len(notes) > 1:
        for position, note in enumerate(notes, start=1):
            if note.patient_name is None:
                note.patient_name = f"Patient {position}"
    return notes


def _decode_values(text: str) -> list:
    """Every JSON value in ``text``, which is usually exactly one.

    strict=False allows raw control characters inside string values. Every SOAP field is a
    multi-line string (one idea per line), and a model that writes those breaks as real
    newlines rather than \n escapes produces JSON that a strict parse rejects as an
    unterminated string -- throwing away a note that was otherwise complete. Six of 25 eval
    cases failed exactly this way.

    Scanning for further values after the first handles the reply that prints one complete
    object per animal. What it does **not** do is salvage: trailing text that isn't JSON, and
    a value cut off mid-way, both still refuse the whole reply. Either could be an animal the
    model narrated rather than encoded, and filing the half that parsed would put an
    incomplete record in a patient's chart.
    """
    decoder = json.JSONDecoder(strict=False)
    values = []
    position = 0
    while True:
        while position < len(text) and text[position].isspace():
            position += 1
        if position >= len(text):
            return values
        try:
            value, position = decoder.raw_decode(text, position)
        except json.JSONDecodeError as exc:
            # The position is metadata (line/column/char offset), not note text.
            raise NoteParsingError(f"model did not return valid JSON: {exc}") from exc
        values.append(value)


def _parse_patient(entry) -> SoapNote:
    if not isinstance(entry, dict):
        raise NoteParsingError("model response patient entry is not an object")
    for field in _SOAP_FIELDS:
        if field not in entry:
            raise NoteParsingError(f"model response missing field: {field!r}")
        if not isinstance(entry[field], str):
            raise NoteParsingError(f"model response field {field!r} is not a string")
    name = entry.get("patient_name")
    if name is not None and not isinstance(name, str):
        raise NoteParsingError("model response field 'patient_name' is not a string")
    return SoapNote(
        subjective=entry["subjective"],
        objective=entry["objective"],
        assessment=entry["assessment"],
        plan=entry["plan"],
        # Optional: a blank or missing name leaves the patient unnamed.
        patient_name=(name or "").strip() or None,
    )


def extract_reply_text(response, path):
    """The model's text from a provider's JSON reply, following ``path`` (keys and
    indexes). A reply with no text there -- a refusal, a blocked prompt, an empty
    candidate, a non-JSON body -- is a NoteParsingError, so the backend keeps the
    transcript (202) instead of failing the whole request with a raw 500.
    """
    try:
        value = response.json()
        for step in path:
            value = value[step]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise NoteParsingError(
            f"provider reply had no note text ({type(exc).__name__})"
        ) from exc
    if not isinstance(value, str):
        raise NoteParsingError("provider reply had no note text")
    return value
