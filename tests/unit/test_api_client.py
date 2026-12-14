import json

import httpx
import pytest
import respx

from vet_soap_notetaker.api_client import (
    GENERATE_CONNECT_TIMEOUT_SECONDS,
    ApiClient,
    ApiClientError,
    Appointment,
    BackendUnreachableError,
    Exam,
    ExamDraft,
    ExamNotFoundError,
    NoSpeechError,
    NotePendingError,
    PatientNote,
)


@respx.mock
def test_generate_soap_note_posts_audio_bytes_and_returns_parsed_note():
    route = respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(
            200,
            json={
                "subjective": "Patient presented for annual checkup.",
                "objective": "Temp 101.5F, HR 120bpm.",
                "assessment": "Healthy adult canine.",
                "plan": "Continue current diet, recheck in 1 year.",
            },
        )
    )

    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)
    note = client.generate_soap_note(b"RIFF....fake-wav-bytes....")

    assert route.called
    request = route.calls.last.request
    assert request.content == b"RIFF....fake-wav-bytes...."
    assert note.subjective == "Patient presented for annual checkup."
    assert note.objective == "Temp 101.5F, HR 120bpm."
    assert note.assessment == "Healthy adult canine."
    assert note.plan == "Continue current diet, recheck in 1 year."


@respx.mock
def test_generate_soap_note_parses_transcript_from_response():
    respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(
            200,
            json={
                "subjective": "sub",
                "objective": "obj",
                "assessment": "assess",
                "plan": "plan",
                "transcript": "The owner reports the dog has been vomiting since yesterday.",
            },
        )
    )

    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)
    note = client.generate_soap_note(b"RIFF....")

    assert note.transcript == "The owner reports the dog has been vomiting since yesterday."


@respx.mock
def test_generate_soap_note_defaults_transcript_to_empty_when_absent():
    # Older backends respond without a transcript field; the client must not
    # crash and should surface an empty transcript rather than raising.
    respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(
            200,
            json={
                "subjective": "sub",
                "objective": "obj",
                "assessment": "assess",
                "plan": "plan",
            },
        )
    )

    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)
    note = client.generate_soap_note(b"RIFF....")

    assert note.transcript == ""


@respx.mock
def test_generate_soap_note_raises_api_client_error_on_timeout():
    respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        side_effect=httpx.TimeoutException("timed out")
    )

    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=5)

    with pytest.raises(ApiClientError, match="timed out"):
        client.generate_soap_note(b"RIFF....")


@respx.mock
def test_generate_soap_note_raises_api_client_error_on_connection_refused():
    respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        side_effect=httpx.ConnectError("connection refused")
    )

    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=5)

    with pytest.raises(ApiClientError, match="connection refused"):
        client.generate_soap_note(b"RIFF....")


@respx.mock
def test_generate_soap_note_raises_api_client_error_on_http_error_status():
    respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(500, json={"error": "internal server error"})
    )

    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=5)

    with pytest.raises(ApiClientError, match="500"):
        client.generate_soap_note(b"RIFF....")


@respx.mock
def test_generate_soap_note_raises_no_speech_error_on_a_422():
    respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(422, json={"error": "no speech detected"})
    )

    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=5)

    with pytest.raises(NoSpeechError):
        client.generate_soap_note(b"RIFF....")
    # Unaware callers still catch it as a plain backend failure.
    assert issubclass(NoSpeechError, ApiClientError)


@respx.mock
def test_generate_soap_note_sends_authorization_header_when_api_key_configured():
    route = respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(
            200,
            json={
                "subjective": "sub",
                "objective": "obj",
                "assessment": "assess",
                "plan": "plan",
            },
        )
    )

    client = ApiClient(
        endpoint="https://vet_soap_notetaker.example.com/api/soap",
        timeout_seconds=30,
        api_key="secret-token",
    )
    client.generate_soap_note(b"RIFF....")

    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer secret-token"


@respx.mock
def test_generate_soap_note_omits_authorization_header_when_no_api_key():
    route = respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(
            200,
            json={
                "subjective": "sub",
                "objective": "obj",
                "assessment": "assess",
                "plan": "plan",
            },
        )
    )

    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)
    client.generate_soap_note(b"RIFF....")

    request = route.calls.last.request
    assert "Authorization" not in request.headers


@respx.mock
def test_generate_soap_note_raises_api_client_error_on_malformed_json():
    respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(200, json={"subjective": "only one field present"})
    )

    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=5)

    with pytest.raises(ApiClientError, match="objective"):
        client.generate_soap_note(b"RIFF....")


@respx.mock
def test_fetch_pending_injections_returns_requests_list():
    route = respx.get("https://vet_soap_notetaker.example.com/api/injections/pending").mock(
        return_value=httpx.Response(
            200,
            json={
                "requests": [
                    {
                        "id": "req-1",
                        "exam_id": "exam-1",
                        "created_at": "2026-09-22T00:00:00+00:00",
                        "status": "pending",
                        "outcome": None,
                        "exam": {
                            "id": "exam-1",
                            "subjective": "s",
                            "objective": "o",
                            "assessment": "a",
                            "plan": "p",
                            "transcript": "t",
                        },
                    }
                ]
            },
        )
    )

    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=5)
    requests = client.fetch_pending_injections()

    assert route.called
    assert len(requests) == 1
    assert requests[0]["id"] == "req-1"
    assert requests[0]["exam"]["assessment"] == "a"


@respx.mock
def test_fetch_pending_injections_sends_bearer_token_when_configured():
    route = respx.get("https://vet_soap_notetaker.example.com/api/injections/pending").mock(
        return_value=httpx.Response(200, json={"requests": []})
    )

    client = ApiClient(
        endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=5, api_key="secret"
    )
    assert client.fetch_pending_injections() == []
    assert route.calls.last.request.headers["Authorization"] == "Bearer secret"


@respx.mock
def test_fetch_pending_injections_raises_api_client_error_on_transport_failure():
    respx.get("https://vet_soap_notetaker.example.com/api/injections/pending").mock(
        side_effect=httpx.ConnectError("connection refused")
    )

    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=5)

    with pytest.raises(ApiClientError):
        client.fetch_pending_injections()


@respx.mock
def test_fetch_pending_injections_raises_on_http_error_status():
    respx.get("https://vet_soap_notetaker.example.com/api/injections/pending").mock(
        return_value=httpx.Response(500, text="boom")
    )

    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=5)

    with pytest.raises(ApiClientError, match="500"):
        client.fetch_pending_injections()


@respx.mock
def test_ack_injection_posts_outcome_to_the_request_endpoint():
    route = respx.post("https://vet_soap_notetaker.example.com/api/injections/req-1/ack").mock(
        return_value=httpx.Response(200, json={"id": "req-1", "status": "done"})
    )

    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=5)
    client.ack_injection("req-1", outcome="injected")

    assert route.called
    assert json.loads(route.calls.last.request.content) == {"outcome": "injected"}


@respx.mock
def test_ack_injection_raises_api_client_error_on_transport_failure():
    respx.post("https://vet_soap_notetaker.example.com/api/injections/req-1/ack").mock(
        side_effect=httpx.ConnectError("connection refused")
    )

    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=5)

    with pytest.raises(ApiClientError):
        client.ack_injection("req-1", outcome="injected")


_NOTE_JSON = {"subjective": "s", "objective": "o", "assessment": "a", "plan": "p"}


def _sent_timeout(route):
    return route.calls.last.request.extensions["timeout"]


@respx.mock
def test_generate_soap_note_waits_long_for_the_provider_but_connects_fast():
    # Transcription + note generation can take minutes, so the read timeout is
    # long -- but an unreachable backend (stale IP) must still fail fast.
    route = respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(200, json=_NOTE_JSON)
    )
    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)

    client.generate_soap_note(b"RIFF....")

    timeout = _sent_timeout(route)
    assert timeout["read"] == 480
    assert timeout["connect"] == GENERATE_CONNECT_TIMEOUT_SECONDS


@respx.mock
def test_generate_soap_note_uses_a_custom_generate_timeout():
    route = respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(200, json=_NOTE_JSON)
    )
    client = ApiClient(
        endpoint="https://vet_soap_notetaker.example.com/api/soap",
        timeout_seconds=30,
        generate_timeout_seconds=600,
    )

    client.generate_soap_note(b"RIFF....")

    assert _sent_timeout(route)["read"] == 600


@respx.mock
def test_quick_calls_keep_the_short_timeout():
    history = respx.get("https://vet_soap_notetaker.example.com/api/appointments").mock(
        return_value=httpx.Response(200, json={"appointments": []})
    )
    pending = respx.get("https://vet_soap_notetaker.example.com/api/injections/pending").mock(
        return_value=httpx.Response(200, json={"requests": []})
    )
    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)

    client.list_appointments()
    client.fetch_pending_injections()

    assert _sent_timeout(history)["read"] == 30
    assert _sent_timeout(pending)["read"] == 30


_PENDING_EXAM_JSON = {
    "id": "exam-123",
    "created_at": "2026-10-13T00:00:00+00:00",
    "patient_name": None,
    "subjective": "",
    "objective": "",
    "assessment": "",
    "plan": "",
    "transcript": "ZZ_TRANSCRIPT_SENTINEL owner reports vomiting",
    "note_pending": True,
}


@respx.mock
def test_generate_soap_note_raises_note_pending_with_the_exam_id_on_202():
    # 202 = transcript saved on the backend, note generation failed. The caller
    # finishes the note via complete_note(exam_id) instead of re-uploading audio.
    respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(202, json=_PENDING_EXAM_JSON)
    )
    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)

    with pytest.raises(NotePendingError) as excinfo:
        client.generate_soap_note(b"RIFF....")

    assert excinfo.value.exam_id == "exam-123"
    # It's still an ApiClientError, so callers that don't know about it fail safe.
    assert isinstance(excinfo.value, ApiClientError)
    # The response body (with the transcript) must not leak into the message,
    # which ends up in the error flyout and the log file.
    assert "ZZ_TRANSCRIPT_SENTINEL" not in str(excinfo.value)


@respx.mock
def test_generate_soap_note_treats_a_202_without_an_exam_id_as_a_plain_error():
    respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(202, json={"unexpected": True})
    )
    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)

    with pytest.raises(ApiClientError) as excinfo:
        client.generate_soap_note(b"RIFF....")

    assert not isinstance(excinfo.value, NotePendingError)


@respx.mock
def test_complete_note_posts_to_the_exam_note_endpoint_and_returns_the_note():
    route = respx.post("https://vet_soap_notetaker.example.com/api/exams/exam-123/note").mock(
        return_value=httpx.Response(
            200, json={**_PENDING_EXAM_JSON, **_NOTE_JSON, "note_pending": False}
        )
    )
    client = ApiClient(
        endpoint="https://vet_soap_notetaker.example.com/api/soap",
        timeout_seconds=30,
        api_key="secret-token",
    )

    note = client.complete_note("exam-123")

    assert note.subjective == "s"
    assert note.plan == "p"
    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer secret-token"
    # Note generation can take minutes: long read, short connect.
    assert _sent_timeout(route)["read"] == 480
    assert _sent_timeout(route)["connect"] == GENERATE_CONNECT_TIMEOUT_SECONDS


@respx.mock
def test_complete_note_raises_exam_not_found_on_404():
    respx.post("https://vet_soap_notetaker.example.com/api/exams/gone/note").mock(
        return_value=httpx.Response(404, json={"error": "exam not found"})
    )
    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)

    with pytest.raises(ExamNotFoundError):
        client.complete_note("gone")


@respx.mock
def test_complete_note_raises_api_client_error_when_note_generation_still_fails():
    respx.post("https://vet_soap_notetaker.example.com/api/exams/exam-123/note").mock(
        return_value=httpx.Response(502, json={"error": "upstream provider error"})
    )
    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)

    with pytest.raises(ApiClientError) as excinfo:
        client.complete_note("exam-123")

    assert not isinstance(excinfo.value, ExamNotFoundError)
    assert not isinstance(excinfo.value, BackendUnreachableError)


@respx.mock
def test_complete_note_raises_api_client_error_on_transport_failure():
    respx.post("https://vet_soap_notetaker.example.com/api/exams/exam-123/note").mock(
        side_effect=httpx.ConnectError("connection refused")
    )
    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)

    # Distinct from an error *response*: the backend never answered, so the
    # offline queue doesn't count it against the note's retry limit.
    with pytest.raises(BackendUnreachableError) as excinfo:
        client.complete_note("exam-123")

    assert isinstance(excinfo.value, ApiClientError)


# --- Analytics identity headers --------------------------------------------

_BASE = "https://vet_soap_notetaker.example.com/api"
_IDENTITY = {"X-POSTHOG-DISTINCT-ID": "demo-vet-1", "X-VSN-Client": "desktop"}
_NOTE_JSON = {"id": "exam-9", "subjective": "s", "objective": "o", "assessment": "a", "plan": "p"}


def _client_with_identity(identity=None):
    return ApiClient(
        endpoint=f"{_BASE}/soap",
        timeout_seconds=30,
        api_key="secret-token",
        extra_headers=lambda: dict(identity or _IDENTITY),
    )


@respx.mock
@pytest.mark.parametrize(
    "method, url, call",
    [
        ("POST", f"{_BASE}/soap", lambda c: c.generate_soap_note(b"RIFF")),
        ("POST", f"{_BASE}/exams/e1/note", lambda c: c.complete_note("e1")),
        ("GET", f"{_BASE}/injections/pending", lambda c: c.fetch_pending_injections()),
        ("POST", f"{_BASE}/injections/r1/ack", lambda c: c.ack_injection("r1", "delivered")),
    ],
)
def test_every_request_carries_the_analytics_identity_headers(method, url, call):
    body = {"exams": [], "requests": [], **_NOTE_JSON}
    route = respx.route(method=method, url=url).mock(return_value=httpx.Response(200, json=body))

    call(_client_with_identity())

    headers = route.calls.last.request.headers
    assert headers["X-POSTHOG-DISTINCT-ID"] == "demo-vet-1"
    assert headers["X-VSN-Client"] == "desktop"
    assert headers["Authorization"] == "Bearer secret-token"


@respx.mock
def test_identity_headers_are_read_fresh_for_each_request():
    route = respx.get(f"{_BASE}/appointments").mock(
        return_value=httpx.Response(200, json={"appointments": []})
    )
    identity = dict(_IDENTITY)
    client = _client_with_identity()
    client.extra_headers = lambda: dict(identity)

    client.list_appointments()
    identity["X-POSTHOG-DISTINCT-ID"] = "someone-else"
    client.list_appointments()

    assert route.calls.last.request.headers["X-POSTHOG-DISTINCT-ID"] == "someone-else"


@respx.mock
def test_generate_soap_note_sends_the_recording_length_and_keeps_the_exam_id():
    route = respx.post(f"{_BASE}/soap").mock(return_value=httpx.Response(200, json=_NOTE_JSON))

    note = _client_with_identity().generate_soap_note(b"RIFF", audio_duration_ms=93500)

    assert route.calls.last.request.headers["X-Audio-Duration-Ms"] == "93500"
    assert note.exam_id == "exam-9"


@respx.mock
def test_generate_soap_note_omits_the_recording_length_when_unknown():
    route = respx.post(f"{_BASE}/soap").mock(return_value=httpx.Response(200, json=_NOTE_JSON))

    ApiClient(endpoint=f"{_BASE}/soap", timeout_seconds=30).generate_soap_note(b"RIFF")

    assert "X-Audio-Duration-Ms" not in route.calls.last.request.headers


@respx.mock
def test_generate_soap_note_raises_backend_unreachable_when_there_is_no_answer():
    # Lets the pipeline (and its analytics) tell "backend down" from "provider failed".
    respx.post(f"{_BASE}/soap").mock(side_effect=httpx.ConnectError("refused"))

    with pytest.raises(BackendUnreachableError):
        ApiClient(endpoint=f"{_BASE}/soap", timeout_seconds=30).generate_soap_note(b"RIFF")


# --- Appointments (one recording, one exam per animal) ----------------------

_EXAM_IN_APPOINTMENT = {
    "id": "exam-1",
    "appointment_id": "appt-1",
    "created_at": "2026-11-23T09:00:00+00:00",
    "patient_name": "Bella",
    "subjective": "s1",
    "objective": "o1",
    "assessment": "a1",
    "plan": "p1",
    "note_pending": False,
}
_APPOINTMENT_JSON = {
    "id": "appt-1",
    "created_at": "2026-11-23T09:00:00+00:00",
    "transcript": "Bella the dog and Max the cat",
    "note_pending": False,
    "status": "complete",
    "exams": [
        _EXAM_IN_APPOINTMENT,
        {**_EXAM_IN_APPOINTMENT, "id": "exam-2", "patient_name": None, "plan": "p2"},
    ],
}


def _client():
    return ApiClient(endpoint=f"{_BASE}/soap", timeout_seconds=30)


@respx.mock
def test_generate_soap_note_keeps_the_patient_name_and_appointment_id():
    respx.post(f"{_BASE}/soap").mock(
        return_value=httpx.Response(
            200, json={**_EXAM_IN_APPOINTMENT, "transcript": "t"}
        )
    )

    note = _client().generate_soap_note(b"RIFF")

    assert note.patient_name == "Bella"
    assert note.appointment_id == "appt-1"


def test_exam_from_dict_reads_its_appointment_and_pending_flag():
    exam = Exam.from_dict({**_EXAM_IN_APPOINTMENT, "note_pending": True})

    assert exam.appointment_id == "appt-1"
    assert exam.note_pending is True


def test_exam_from_dict_defaults_when_an_older_backend_omits_them():
    data = {k: v for k, v in _EXAM_IN_APPOINTMENT.items() if k not in ("appointment_id", "note_pending")}

    exam = Exam.from_dict(data)

    assert exam.appointment_id is None
    assert exam.note_pending is False


@respx.mock
def test_list_appointments_parses_each_appointment_and_its_animals():
    respx.get(f"{_BASE}/appointments").mock(
        return_value=httpx.Response(200, json={"appointments": [_APPOINTMENT_JSON]})
    )

    [appointment] = _client().list_appointments()

    assert isinstance(appointment, Appointment)
    assert appointment.id == "appt-1"
    assert appointment.status == "complete"
    assert appointment.transcript == "Bella the dog and Max the cat"
    assert [e.id for e in appointment.exams] == ["exam-1", "exam-2"]
    assert [e.patient_name for e in appointment.exams] == ["Bella", None]
    # The animals share the appointment's transcript.
    assert appointment.exams[1].transcript == "Bella the dog and Max the cat"
    assert appointment.exams[1].plan == "p2"


def test_appointment_from_dict_derives_a_status_an_older_backend_omits():
    data = {k: v for k, v in _APPOINTMENT_JSON.items() if k != "status"}

    assert Appointment.from_dict({**data, "note_pending": True}).status == "note_pending"
    assert Appointment.from_dict(data).status == "complete"


@respx.mock
def test_get_appointment_reads_one_appointment():
    respx.get(f"{_BASE}/appointments/appt-1").mock(
        return_value=httpx.Response(200, json=_APPOINTMENT_JSON)
    )

    appointment = _client().get_appointment("appt-1")

    assert appointment.id == "appt-1"
    assert len(appointment.exams) == 2


@respx.mock
def test_get_appointment_raises_exam_not_found_on_404():
    respx.get(f"{_BASE}/appointments/gone").mock(
        return_value=httpx.Response(404, json={"error": "appointment not found"})
    )

    with pytest.raises(ExamNotFoundError):
        _client().get_appointment("gone")


@respx.mock
def test_save_appointment_puts_the_whole_appointment():
    route = respx.put(f"{_BASE}/appointments/appt-1").mock(
        return_value=httpx.Response(200, json=_APPOINTMENT_JSON)
    )
    exams = [
        ExamDraft(id="exam-1", patient_name="Bella", subjective="s", objective="o", assessment="a", plan="p"),
        ExamDraft(id=None, patient_name="Max", subjective="s2", objective="o2", assessment="a2", plan="p2"),
    ]

    saved = _client().save_appointment("appt-1", transcript="edited", exams=exams)

    assert json.loads(route.calls.last.request.content) == {
        "transcript": "edited",
        "exams": [
            {"id": "exam-1", "patient_name": "Bella", "subjective": "s", "objective": "o", "assessment": "a", "plan": "p"},
            {"id": None, "patient_name": "Max", "subjective": "s2", "objective": "o2", "assessment": "a2", "plan": "p2"},
        ],
    }
    assert saved.id == "appt-1"


@respx.mock
def test_save_appointment_raises_on_http_error_status():
    respx.put(f"{_BASE}/appointments/appt-1").mock(
        return_value=httpx.Response(409, json={"error": "recording still processing"})
    )

    with pytest.raises(ApiClientError):
        _client().save_appointment("appt-1", transcript="t", exams=[])


@respx.mock
def test_delete_appointment_sends_delete():
    route = respx.delete(f"{_BASE}/appointments/appt-1").mock(
        return_value=httpx.Response(200, json={"status": "deleted"})
    )

    _client().delete_appointment("appt-1")

    assert route.called


@respx.mock
def test_retry_appointment_posts_to_retry():
    route = respx.post(f"{_BASE}/appointments/appt-1/retry").mock(
        return_value=httpx.Response(202, json={**_APPOINTMENT_JSON, "status": "processing"})
    )

    appointment = _client().retry_appointment("appt-1")

    assert route.called
    assert appointment.status == "processing"


@respx.mock
def test_complete_appointment_notes_posts_to_notes_with_the_long_timeout():
    route = respx.post(f"{_BASE}/appointments/appt-1/notes").mock(
        return_value=httpx.Response(200, json=_APPOINTMENT_JSON)
    )

    appointment = _client().complete_appointment_notes("appt-1")

    assert appointment.status == "complete"
    assert _sent_timeout(route)["read"] == 480
    assert _sent_timeout(route)["connect"] == GENERATE_CONNECT_TIMEOUT_SECONDS


@respx.mock
def test_regenerate_appointment_returns_one_note_per_animal():
    route = respx.post(f"{_BASE}/appointments/regenerate").mock(
        return_value=httpx.Response(
            200,
            json={
                "transcript": "t",
                "patients": [
                    {"patient_name": "Bella", "subjective": "s1", "objective": "o1", "assessment": "a1", "plan": "p1"},
                    {"patient_name": "Max", "subjective": "s2", "objective": "o2", "assessment": "a2", "plan": "p2"},
                ],
            },
        )
    )

    notes = _client().regenerate_appointment("t", appointment_id="appt-1")

    assert json.loads(route.calls.last.request.content) == {
        "transcript": "t",
        "appointment_id": "appt-1",
    }
    assert notes == [
        PatientNote(patient_name="Bella", subjective="s1", objective="o1", assessment="a1", plan="p1"),
        PatientNote(patient_name="Max", subjective="s2", objective="o2", assessment="a2", plan="p2"),
    ]
    assert _sent_timeout(route)["read"] == 480


@respx.mock
@pytest.mark.parametrize(
    "method, url, call",
    [
        ("GET", f"{_BASE}/appointments", lambda c: c.list_appointments()),
        ("GET", f"{_BASE}/appointments/a1", lambda c: c.get_appointment("a1")),
        ("PUT", f"{_BASE}/appointments/a1", lambda c: c.save_appointment("a1", transcript="t", exams=[])),
        ("DELETE", f"{_BASE}/appointments/a1", lambda c: c.delete_appointment("a1")),
        ("POST", f"{_BASE}/appointments/a1/retry", lambda c: c.retry_appointment("a1")),
        ("POST", f"{_BASE}/appointments/a1/notes", lambda c: c.complete_appointment_notes("a1")),
        ("POST", f"{_BASE}/appointments/regenerate", lambda c: c.regenerate_appointment("t")),
    ],
)
def test_appointment_requests_carry_identity_and_map_failures(method, url, call):
    route = respx.route(method=method, url=url).mock(
        return_value=httpx.Response(
            200, json={"appointments": [], "patients": [], **_APPOINTMENT_JSON}
        )
    )

    call(_client_with_identity())

    headers = route.calls.last.request.headers
    assert headers["X-POSTHOG-DISTINCT-ID"] == "demo-vet-1"
    assert headers["Authorization"] == "Bearer secret-token"

    # No answer at all is told apart from an error reply, like complete_note.
    route.mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(BackendUnreachableError):
        call(_client_with_identity())
    route.mock(return_value=httpx.Response(500, json={"error": "boom"}))
    with pytest.raises(ApiClientError) as excinfo:
        call(_client_with_identity())
    assert not isinstance(excinfo.value, BackendUnreachableError)


# --- a busy backend: the status and reason reach the caller --------------------


@respx.mock
def test_an_error_response_carries_its_status_and_reason():
    # The vet-facing wording is chosen from these, not pasted out of the body: interpolating
    # the body put `backend returned 503: {"error": "..."}` on screen, JSON braces and all.
    respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(
            503,
            json={"error": "Service received too many requests.", "reason": "rate_limited"},
            headers={"Retry-After": "45"},
        )
    )
    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)

    with pytest.raises(ApiClientError) as excinfo:
        client.generate_soap_note(b"RIFF")

    assert excinfo.value.status == 503
    assert excinfo.value.reason == "rate_limited"
    assert excinfo.value.retry_after == 45


@respx.mock
def test_an_error_response_with_no_reason_leaves_it_unset():
    respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(502, json={"error": "upstream provider unreachable"})
    )
    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)

    with pytest.raises(ApiClientError) as excinfo:
        client.generate_soap_note(b"RIFF")

    assert excinfo.value.status == 502
    assert excinfo.value.reason is None
    assert excinfo.value.retry_after is None


@respx.mock
def test_a_reason_that_is_not_identifier_shaped_is_ignored():
    # Same rule as everywhere else a response body is read: identifiers only, never prose.
    respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        return_value=httpx.Response(503, json={"error": "x", "reason": "we are very busy!"})
    )
    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)

    with pytest.raises(ApiClientError) as excinfo:
        client.generate_soap_note(b"RIFF")

    assert excinfo.value.reason is None


@respx.mock
def test_an_unreachable_backend_has_no_status_at_all():
    # BackendUnreachableError already means this, and the queue relies on it; the attribute
    # has to agree.
    respx.post("https://vet_soap_notetaker.example.com/api/soap").mock(
        side_effect=httpx.ConnectError("connection refused")
    )
    client = ApiClient(endpoint="https://vet_soap_notetaker.example.com/api/soap", timeout_seconds=30)

    with pytest.raises(ApiClientError) as excinfo:
        client.generate_soap_note(b"RIFF")

    assert excinfo.value.status is None
