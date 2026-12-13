import logging
import httpx
import pytest
from fastapi.testclient import TestClient

from vet_soap_notetaker_backend.app import create_app
from vet_soap_notetaker_backend.llm.note_generation.parsing import NoteParsingError
from vet_soap_notetaker_backend.schemas import SoapNote, SoapResult
from vet_soap_notetaker_backend.llm.transcription.gemini_transcriber import TranscriptionError


class FakePipeline:
    def __init__(
        self, note=None, transcript="", transcribe_error=None, note_error=None, notes=None
    ):
        # One note per animal; most tests only need the one.
        self.notes = notes if notes is not None else [note]
        self.transcript = transcript
        # Errors are per-stage: a transcription failure is fatal (502), while a
        # note-generation failure after a good transcript is recoverable (202 partial).
        self.transcribe_error = transcribe_error
        self.note_error = note_error
        self.received_audio = None
        self.received_mime = None
        self.received_transcript = None

    def transcribe(self, audio_bytes, mime_type="audio/wav"):
        self.received_audio = audio_bytes
        self.received_mime = mime_type
        if self.transcribe_error is not None:
            raise self.transcribe_error
        return self.transcript

    def generate_from_transcript(self, transcript):
        self.received_transcript = transcript
        if self.note_error is not None:
            raise self.note_error
        # Echo the caller's transcript back, mirroring the real pipeline.
        return SoapResult(notes=self.notes, transcript=transcript)


def test_create_soap_note_returns_200_with_note_and_transcript_json(make_config):
    note = SoapNote(subjective="s", objective="o", assessment="a", plan="p")
    pipeline = FakePipeline(note=note, transcript="owner reports vomiting")
    app = create_app(config=make_config(), pipeline=pipeline)
    client = TestClient(app)

    response = client.post(
        "/api/soap", content=b"RIFF....audio....", headers={"Content-Type": "audio/wav"}
    )

    assert response.status_code == 200
    body = response.json()
    # The note is now persisted, so the response also carries an id + timestamp.
    assert body["subjective"] == "s"
    assert body["objective"] == "o"
    assert body["assessment"] == "a"
    assert body["plan"] == "p"
    assert body["transcript"] == "owner reports vomiting"
    assert body["id"]
    assert body["created_at"]
    assert pipeline.received_audio == b"RIFF....audio...."


def test_create_soap_note_persists_patient_name_from_the_note(make_config):
    note = SoapNote(
        subjective="s", objective="o", assessment="a", plan="p", patient_name="Bella"
    )
    pipeline = FakePipeline(note=note, transcript="Bella, three-year-old spayed lab")
    app = create_app(config=make_config(), pipeline=pipeline)
    client = TestClient(app)

    response = client.post("/api/soap", content=b"RIFF....audio....")

    assert response.status_code == 200
    assert response.json()["patient_name"] == "Bella"


def test_create_soap_note_rejects_missing_bearer_token_when_backend_api_key_configured(
    make_config,
):
    pipeline = FakePipeline(note=SoapNote(subjective="s", objective="o", assessment="a", plan="p"))
    app = create_app(config=make_config(backend_api_key="secret"), pipeline=pipeline)
    client = TestClient(app)

    response = client.post("/api/soap", content=b"RIFF....")

    assert response.status_code == 401


def test_create_soap_note_rejects_wrong_bearer_token(make_config):
    pipeline = FakePipeline(note=SoapNote(subjective="s", objective="o", assessment="a", plan="p"))
    app = create_app(config=make_config(backend_api_key="secret"), pipeline=pipeline)
    client = TestClient(app)

    response = client.post(
        "/api/soap", content=b"RIFF....", headers={"Authorization": "Bearer wrong-token"}
    )

    assert response.status_code == 401


def test_create_soap_note_accepts_correct_bearer_token(make_config):
    note = SoapNote(subjective="s", objective="o", assessment="a", plan="p")
    pipeline = FakePipeline(note=note)
    app = create_app(config=make_config(backend_api_key="secret"), pipeline=pipeline)
    client = TestClient(app)

    response = client.post(
        "/api/soap", content=b"RIFF....", headers={"Authorization": "Bearer secret"}
    )

    assert response.status_code == 200


def test_create_soap_note_returns_502_when_upstream_provider_unreachable(make_config):
    pipeline = FakePipeline(transcribe_error=httpx.ConnectError("connection refused"))
    app = create_app(config=make_config(), pipeline=pipeline)
    client = TestClient(app)

    response = client.post("/api/soap", content=b"RIFF....")

    assert response.status_code == 502


def test_create_soap_note_returns_502_when_upstream_returns_error_status(make_config):
    pipeline = FakePipeline(
        transcribe_error=httpx.HTTPStatusError(
            "bad request", request=httpx.Request("POST", "https://example.com"),
            response=httpx.Response(400, request=httpx.Request("POST", "https://example.com")),
        )
    )
    app = create_app(config=make_config(), pipeline=pipeline)
    client = TestClient(app)

    response = client.post("/api/soap", content=b"RIFF....")

    assert response.status_code == 502


def test_create_soap_note_returns_502_when_transcription_yields_no_content(make_config):
    pipeline = FakePipeline(transcribe_error=TranscriptionError("Gemini returned no transcribable content"))
    app = create_app(config=make_config(), pipeline=pipeline)
    client = TestClient(app)

    response = client.post("/api/soap", content=b"RIFF....")

    assert response.status_code == 502


def test_create_soap_note_returns_400_on_empty_body(make_config):
    pipeline = FakePipeline(note=None)
    app = create_app(config=make_config(), pipeline=pipeline)
    client = TestClient(app)

    response = client.post("/api/soap", content=b"")

    assert response.status_code == 400
    assert pipeline.received_audio is None


def test_regenerate_returns_200_with_note_from_transcript(make_config):
    note = SoapNote(subjective="s", objective="o", assessment="a", plan="p")
    pipeline = FakePipeline(note=note)
    app = create_app(config=make_config(), pipeline=pipeline)
    client = TestClient(app)

    response = client.post(
        "/api/soap/regenerate", json={"transcript": "the corrected transcript"}
    )

    assert response.status_code == 200
    assert response.json() == {
        "subjective": "s",
        "objective": "o",
        "assessment": "a",
        "plan": "p",
        "patient_name": None,
        "transcript": "the corrected transcript",
        "patients": [note.to_dict()],
    }
    assert pipeline.received_transcript == "the corrected transcript"


def test_regenerate_returns_400_on_missing_transcript(make_config):
    pipeline = FakePipeline(note=SoapNote(subjective="s", objective="o", assessment="a", plan="p"))
    app = create_app(config=make_config(), pipeline=pipeline)
    client = TestClient(app)

    response = client.post("/api/soap/regenerate", json={})

    assert response.status_code == 400
    assert pipeline.received_transcript is None


def test_regenerate_returns_400_on_blank_transcript(make_config):
    pipeline = FakePipeline(note=SoapNote(subjective="s", objective="o", assessment="a", plan="p"))
    app = create_app(config=make_config(), pipeline=pipeline)
    client = TestClient(app)

    response = client.post("/api/soap/regenerate", json={"transcript": "   "})

    assert response.status_code == 400


def test_regenerate_requires_bearer_token_when_backend_api_key_configured(make_config):
    pipeline = FakePipeline(note=SoapNote(subjective="s", objective="o", assessment="a", plan="p"))
    app = create_app(config=make_config(backend_api_key="secret"), pipeline=pipeline)
    client = TestClient(app)

    response = client.post("/api/soap/regenerate", json={"transcript": "t"})

    assert response.status_code == 401


def test_regenerate_returns_502_when_note_generation_fails(make_config):
    pipeline = FakePipeline(
        note=SoapNote(subjective="s", objective="o", assessment="a", plan="p"),
        note_error=httpx.ConnectError("connection refused"),
    )
    app = create_app(config=make_config(), pipeline=pipeline)
    client = TestClient(app)

    response = client.post("/api/soap/regenerate", json={"transcript": "t"})

    assert response.status_code == 502


# --- Cross-device sync: history + exam editing ------------------------------

from vet_soap_notetaker_backend.injection_queue import InjectionQueue  # noqa: E402
from vet_soap_notetaker_backend.store import ExamStore  # noqa: E402


def _note(a="a"):
    return SoapNote(subjective="s", objective="o", assessment=a, plan="p")


def test_create_soap_note_persists_exam_so_it_appears_in_history(make_config):
    note = SoapNote(subjective="s", objective="o", assessment="a", plan="p")
    pipeline = FakePipeline(note=note, transcript="owner reports vomiting")
    store = ExamStore()
    app = create_app(config=make_config(), pipeline=pipeline, store=store)
    client = TestClient(app)

    posted = client.post("/api/soap", content=b"RIFF....").json()
    history = client.get("/api/history").json()

    assert [e["id"] for e in history["exams"]] == [posted["id"]]
    assert history["exams"][0]["transcript"] == "owner reports vomiting"


def test_history_returns_exams_newest_first(make_config):
    store = ExamStore()
    first = store.add(_note("first"), transcript="t1")
    second = store.add(_note("second"), transcript="t2")
    app = create_app(config=make_config(), pipeline=FakePipeline(note=_note()), store=store)
    client = TestClient(app)

    exams = client.get("/api/history").json()["exams"]

    assert [e["id"] for e in exams] == [second.id, first.id]


def test_history_requires_bearer_token_when_backend_api_key_configured(make_config):
    app = create_app(
        config=make_config(backend_api_key="secret"),
        pipeline=FakePipeline(note=_note()),
        store=ExamStore(),
    )
    client = TestClient(app)

    assert client.get("/api/history").status_code == 401
    ok = client.get("/api/history", headers={"Authorization": "Bearer secret"})
    assert ok.status_code == 200


def test_get_exam_returns_the_exam_and_404_when_unknown(make_config):
    store = ExamStore()
    exam = store.add(_note(), transcript="t")
    app = create_app(config=make_config(), pipeline=FakePipeline(note=_note()), store=store)
    client = TestClient(app)

    found = client.get(f"/api/exams/{exam.id}")
    assert found.status_code == 200
    assert found.json()["id"] == exam.id

    assert client.get("/api/exams/nope").status_code == 404


def test_update_exam_saves_edits_and_returns_the_updated_exam(make_config):
    store = ExamStore()
    exam = store.add(_note(), transcript="original")
    app = create_app(config=make_config(), pipeline=FakePipeline(note=_note()), store=store)
    client = TestClient(app)

    response = client.put(
        f"/api/exams/{exam.id}",
        json={
            "subjective": "s2",
            "objective": "o2",
            "assessment": "a2",
            "plan": "p2",
            "transcript": "corrected",
        },
    )

    assert response.status_code == 200
    assert response.json()["assessment"] == "a2"
    assert response.json()["transcript"] == "corrected"
    # id + created_at are preserved
    assert response.json()["id"] == exam.id
    assert response.json()["created_at"] == exam.created_at
    assert store.get(exam.id).transcript == "corrected"


def test_update_exam_returns_404_for_unknown_id(make_config):
    app = create_app(config=make_config(), pipeline=FakePipeline(note=_note()), store=ExamStore())
    client = TestClient(app)

    response = client.put(
        "/api/exams/missing",
        json={"subjective": "", "objective": "", "assessment": "", "plan": "", "transcript": ""},
    )

    assert response.status_code == 404


def test_update_exam_returns_400_when_required_fields_missing(make_config):
    store = ExamStore()
    exam = store.add(_note(), transcript="t")
    app = create_app(config=make_config(), pipeline=FakePipeline(note=_note()), store=store)
    client = TestClient(app)

    response = client.put(f"/api/exams/{exam.id}", json={"subjective": "only"})

    assert response.status_code == 400


def test_update_exam_requires_bearer_token_when_backend_api_key_configured(make_config):
    store = ExamStore()
    exam = store.add(_note(), transcript="t")
    app = create_app(
        config=make_config(backend_api_key="secret"),
        pipeline=FakePipeline(note=_note()),
        store=store,
    )
    client = TestClient(app)

    response = client.put(
        f"/api/exams/{exam.id}",
        json={"subjective": "s", "objective": "o", "assessment": "a", "plan": "p", "transcript": "t"},
    )

    assert response.status_code == 401


def test_delete_exam_removes_it_and_returns_200(make_config):
    store = ExamStore()
    exam = store.add(_note(), transcript="t")
    app = create_app(config=make_config(), pipeline=FakePipeline(note=_note()), store=store)
    client = TestClient(app)

    response = client.delete(f"/api/exams/{exam.id}")

    assert response.status_code == 200
    assert response.json()["status"] == "deleted"
    assert store.get(exam.id) is None
    assert client.get(f"/api/exams/{exam.id}").status_code == 404


def test_delete_exam_returns_404_for_unknown_id(make_config):
    app = create_app(config=make_config(), pipeline=FakePipeline(note=_note()), store=ExamStore())
    client = TestClient(app)

    assert client.delete("/api/exams/missing").status_code == 404


def test_delete_exam_requires_bearer_token_when_backend_api_key_configured(make_config):
    store = ExamStore()
    exam = store.add(_note(), transcript="t")
    app = create_app(
        config=make_config(backend_api_key="secret"),
        pipeline=FakePipeline(note=_note()),
        store=store,
    )
    client = TestClient(app)

    assert client.delete(f"/api/exams/{exam.id}").status_code == 401
    ok = client.delete(f"/api/exams/{exam.id}", headers={"Authorization": "Bearer secret"})
    assert ok.status_code == 200


# --- Remote AVImark injection bridge ----------------------------------------


def _app_with(store=None, injection_queue=None, backend_api_key=None, make_config=None):
    return create_app(
        config=make_config(backend_api_key=backend_api_key),
        pipeline=FakePipeline(note=_note()),
        store=store if store is not None else ExamStore(),
        injection_queue=injection_queue if injection_queue is not None else InjectionQueue(),
    )


def test_request_injection_enqueues_and_returns_202(make_config):
    store = ExamStore()
    exam = store.add(_note(), transcript="t")
    queue = InjectionQueue()
    app = _app_with(store=store, injection_queue=queue, make_config=make_config)
    client = TestClient(app)

    response = client.post(f"/api/exams/{exam.id}/inject")

    assert response.status_code == 202
    body = response.json()
    assert body["exam_id"] == exam.id
    assert body["status"] == "pending"
    assert [r.exam_id for r in queue.pending()] == [exam.id]


def test_request_injection_returns_404_for_unknown_exam(make_config):
    app = _app_with(make_config=make_config)
    client = TestClient(app)

    assert client.post("/api/exams/nope/inject").status_code == 404


def test_request_injection_requires_bearer_token_when_configured(make_config):
    store = ExamStore()
    exam = store.add(_note(), transcript="t")
    app = _app_with(store=store, backend_api_key="secret", make_config=make_config)
    client = TestClient(app)

    assert client.post(f"/api/exams/{exam.id}/inject").status_code == 401


def test_pending_injections_enrich_each_request_with_the_current_exam_note(make_config):
    store = ExamStore()
    exam = store.add(_note("needs-injection"), transcript="the transcript")
    queue = InjectionQueue()
    app = _app_with(store=store, injection_queue=queue, make_config=make_config)
    client = TestClient(app)

    client.post(f"/api/exams/{exam.id}/inject")
    pending = client.get("/api/injections/pending").json()["requests"]

    assert len(pending) == 1
    assert pending[0]["exam_id"] == exam.id
    # The desktop needs the note text to paste, resolved fresh so it reflects edits.
    assert pending[0]["exam"]["assessment"] == "needs-injection"
    assert pending[0]["exam"]["transcript"] == "the transcript"


def test_pending_injections_reflect_edits_made_after_the_request(make_config):
    store = ExamStore()
    exam = store.add(_note("before"), transcript="t")
    queue = InjectionQueue()
    app = _app_with(store=store, injection_queue=queue, make_config=make_config)
    client = TestClient(app)

    client.post(f"/api/exams/{exam.id}/inject")
    client.put(
        f"/api/exams/{exam.id}",
        json={
            "subjective": "s",
            "objective": "o",
            "assessment": "after",
            "plan": "p",
            "transcript": "t",
        },
    )
    pending = client.get("/api/injections/pending").json()["requests"]

    assert pending[0]["exam"]["assessment"] == "after"


def test_pending_injections_requires_bearer_token_when_configured(make_config):
    app = _app_with(backend_api_key="secret", make_config=make_config)
    client = TestClient(app)

    assert client.get("/api/injections/pending").status_code == 401


def test_ack_injection_marks_it_done_and_drops_it_from_pending(make_config):
    store = ExamStore()
    exam = store.add(_note(), transcript="t")
    queue = InjectionQueue()
    app = _app_with(store=store, injection_queue=queue, make_config=make_config)
    client = TestClient(app)

    req = client.post(f"/api/exams/{exam.id}/inject").json()
    response = client.post(f"/api/injections/{req['id']}/ack", json={"outcome": "injected"})

    assert response.status_code == 200
    assert response.json()["status"] == "done"
    assert response.json()["outcome"] == "injected"
    assert client.get("/api/injections/pending").json()["requests"] == []


def test_ack_injection_returns_404_for_unknown_request(make_config):
    app = _app_with(make_config=make_config)
    client = TestClient(app)

    response = client.post("/api/injections/missing/ack", json={"outcome": "injected"})

    assert response.status_code == 404


def test_ack_injection_requires_bearer_token_when_configured(make_config):
    app = _app_with(backend_api_key="secret", make_config=make_config)
    client = TestClient(app)

    response = client.post("/api/injections/x/ack", json={"outcome": "injected"})

    assert response.status_code == 401


# --- Partial exam: transcript preserved when note generation fails ----------


def test_create_soap_note_returns_202_and_persists_transcript_when_note_gen_fails(make_config):
    note = SoapNote(subjective="s", objective="o", assessment="a", plan="p")
    pipeline = FakePipeline(
        note=note,
        transcript="owner reports vomiting",
        note_error=httpx.ConnectError("note gen down"),
    )
    store = ExamStore()
    app = create_app(config=make_config(), pipeline=pipeline, store=store)
    client = TestClient(app)

    response = client.post("/api/soap", content=b"RIFF....")

    assert response.status_code == 202
    body = response.json()
    assert body["note_pending"] is True
    assert body["transcript"] == "owner reports vomiting"
    assert body["subjective"] == ""  # note not generated yet
    assert body["id"]
    # The transcript is preserved in history so note-gen can be retried without
    # re-transcribing the audio.
    history = client.get("/api/history").json()["exams"]
    assert history[0]["id"] == body["id"]
    assert history[0]["note_pending"] is True


def test_complete_note_generates_and_persists_from_the_stored_transcript(make_config):
    store = ExamStore()
    pending = store.add(
        SoapNote("", "", "", ""), transcript="owner reports vomiting", note_pending=True
    )
    note = SoapNote(subjective="S", objective="O", assessment="A", plan="P", patient_name="Rex")
    pipeline = FakePipeline(note=note)
    app = create_app(config=make_config(), pipeline=pipeline, store=store)
    client = TestClient(app)

    response = client.post(f"/api/exams/{pending.id}/note")

    assert response.status_code == 200
    body = response.json()
    assert body["assessment"] == "A"
    assert body["patient_name"] == "Rex"
    assert body["note_pending"] is False
    assert body["transcript"] == "owner reports vomiting"
    # Note-gen ran from the stored transcript (no re-transcription).
    assert pipeline.received_transcript == "owner reports vomiting"
    assert store.get(pending.id).note_pending is False
    assert store.get(pending.id).assessment == "A"


def test_complete_note_returns_404_for_unknown_exam(make_config):
    app = create_app(config=make_config(), pipeline=FakePipeline(note=_note()), store=ExamStore())
    client = TestClient(app)

    assert client.post("/api/exams/missing/note").status_code == 404


def test_complete_note_returns_502_and_stays_pending_when_note_gen_still_failing(make_config):
    store = ExamStore()
    pending = store.add(SoapNote("", "", "", ""), transcript="t", note_pending=True)
    pipeline = FakePipeline(note=_note(), note_error=httpx.ConnectError("still down"))
    app = create_app(config=make_config(), pipeline=pipeline, store=store)
    client = TestClient(app)

    response = client.post(f"/api/exams/{pending.id}/note")

    assert response.status_code == 502
    assert store.get(pending.id).note_pending is True


def test_complete_note_requires_bearer_token_when_backend_api_key_configured(make_config):
    store = ExamStore()
    pending = store.add(SoapNote("", "", "", ""), transcript="t", note_pending=True)
    app = create_app(
        config=make_config(backend_api_key="secret"),
        pipeline=FakePipeline(note=_note()),
        store=store,
    )
    client = TestClient(app)

    assert client.post(f"/api/exams/{pending.id}/note").status_code == 401


def test_complete_note_on_a_completed_exam_returns_it_unchanged_without_generating(make_config):
    # The desktop retries "finish this note" from its offline queue, possibly
    # long after the vet filled the exam in by hand. That retry must return the
    # vet's note, not overwrite it -- and not pay for a provider call.
    store = ExamStore()
    pending = store.add(SoapNote("", "", "", ""), transcript="t", note_pending=True)
    store.update(
        pending.id, subjective="vet s", objective="vet o", assessment="vet a",
        plan="vet plan", transcript="t",
    )
    pipeline = FakePipeline(note=_note())
    app = create_app(config=make_config(), pipeline=pipeline, store=store)
    client = TestClient(app)

    response = client.post(f"/api/exams/{pending.id}/note")

    assert response.status_code == 200
    assert response.json()["plan"] == "vet plan"
    assert pipeline.received_transcript is None
    assert store.get(pending.id).plan == "vet plan"


def test_complete_note_keeps_an_edit_saved_while_the_note_was_generating(make_config):
    store = ExamStore()
    pending = store.add(SoapNote("", "", "", ""), transcript="t", note_pending=True)

    class EditDuringGeneration(FakePipeline):
        def generate_from_transcript(self, transcript):
            # The vet saves a hand-written note while the provider is working.
            store.update(
                pending.id, subjective="vet s", objective="vet o", assessment="vet a",
                plan="vet plan", transcript="t",
            )
            return super().generate_from_transcript(transcript)

    app = create_app(
        config=make_config(), pipeline=EditDuringGeneration(note=_note()), store=store
    )
    client = TestClient(app)

    response = client.post(f"/api/exams/{pending.id}/note")

    assert response.status_code == 200
    assert response.json()["plan"] == "vet plan"
    assert store.get(pending.id).plan == "vet plan"


def test_complete_note_returns_404_when_the_exam_is_deleted_while_generating(make_config):
    store = ExamStore()
    pending = store.add(SoapNote("", "", "", ""), transcript="t", note_pending=True)

    class DeleteDuringGeneration(FakePipeline):
        def generate_from_transcript(self, transcript):
            store.delete(pending.id)
            return super().generate_from_transcript(transcript)

    app = create_app(
        config=make_config(), pipeline=DeleteDuringGeneration(note=_note()), store=store
    )
    client = TestClient(app)

    assert client.post(f"/api/exams/{pending.id}/note").status_code == 404


# --- Provider error bodies never echo the raw exception ---------------------
# httpx error text includes the full request URL, and a provider that puts its
# API key in the URL would leak it into the 502 body -- which the desktop and
# mobile apps show on screen and write to their logs.

_SECRET_URL = "https://generativelanguage.googleapis.com/v1beta/models/m:generateContent?key=SECRET_KEY"


def _status_error(status):
    request = httpx.Request("POST", _SECRET_URL)
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(
        f"Server error for url '{_SECRET_URL}'", request=request, response=response
    )


@pytest.mark.parametrize(
    "error, expected",
    [
        (
            httpx.ConnectError(f"connect failed for {_SECRET_URL}", request=httpx.Request("POST", _SECRET_URL)),
            "upstream provider unreachable (ConnectError)",
        ),
        (NoteParsingError("model did not return valid JSON: SECRET_KEY"), "note generation failed (NoteParsingError)"),
        (TranscriptionError("Gemini returned no content SECRET_KEY"), "transcription failed (TranscriptionError)"),
    ],
)
def test_provider_error_body_is_a_safe_summary_without_the_raw_error(make_config, error, expected):
    pipeline = FakePipeline(note=_note(), transcript="t", transcribe_error=error, note_error=error)
    pending = ExamStore()
    exam = pending.add(_note(), "t", note_pending=True)
    client = TestClient(create_app(config=make_config(), pipeline=pipeline, store=pending))

    responses = [
        client.post("/api/soap", content=b"RIFF"),
        client.post("/api/soap/regenerate", json={"transcript": "t"}),
        client.post(f"/api/exams/{exam.id}/note"),
    ]

    for response in responses:
        assert response.status_code == 502
        assert response.json() == {"error": expected}
        assert "SECRET_KEY" not in response.text


def _quota_error(status, *, quota_id=None, retry_delay=None):
    request = httpx.Request("POST", _SECRET_URL)
    details = []
    if quota_id is not None:
        details.append({"violations": [{"quotaId": quota_id}]})
    if retry_delay is not None:
        details.append({"retryDelay": retry_delay})
    response = httpx.Response(
        status,
        json={"error": {"status": "RESOURCE_EXHAUSTED", "message": _SECRET_URL, "details": details}},
        request=request,
    )
    return httpx.HTTPStatusError("boom", request=request, response=response)


# A provider that is momentarily busy is a different answer from one that is broken: the vet
# can act on it, so it gets a 503 with Retry-After and a sentence in plain words instead of
# "upstream provider returned 429". The three kinds need three different answers -- a daily
# quota does not reset for hours, so it must not be told to try again shortly.
@pytest.mark.parametrize(
    "error, retry_after, expected_text",
    [
        (
            _quota_error(429, quota_id="GenerateRequestsPerMinutePerProjectPerModel", retry_delay="41s"),
            "45",
            "Try again in about 45 seconds",
        ),
        (_quota_error(429), "60", "Try again in about 60 seconds"),
        (
            _quota_error(429, quota_id="GenerateRequestsPerDayPerProjectPerModel"),
            None,
            "midnight Pacific",
        ),
        (_status_error(503), "30", "Try again in about 30 seconds"),
        (_status_error(500), "30", "Try again in about 30 seconds"),
    ],
)
def test_a_busy_provider_answers_503_with_how_long_to_wait(
    make_config, error, retry_after, expected_text
):
    pipeline = FakePipeline(note=_note(), transcript="t", transcribe_error=error, note_error=error)
    pending = ExamStore()
    exam = pending.add(_note(), "t", note_pending=True)
    client = TestClient(create_app(config=make_config(), pipeline=pipeline, store=pending))

    responses = [
        client.post("/api/soap", content=b"RIFF"),
        client.post("/api/soap/regenerate", json={"transcript": "t"}),
        client.post(f"/api/exams/{exam.id}/note"),
    ]

    for response in responses:
        assert response.status_code == 503
        assert expected_text in response.json()["error"]
        assert response.headers.get("Retry-After") == retry_after
        # Same rule as every other provider failure: the body says nothing the provider said.
        assert "SECRET_KEY" not in response.text


def test_a_busy_provider_names_its_reason_as_a_code_the_clients_can_branch_on(make_config):
    # The clients pick their own wording (the desktop says the recording is saved and will be
    # retried; the backend can't know that), so the body carries an identifier alongside the
    # sentence rather than making them parse prose.
    error = _quota_error(429, quota_id="GenerateRequestsPerDayPerProjectPerModel")
    pipeline = FakePipeline(note=_note(), transcript="t", note_error=error)
    client = TestClient(create_app(config=make_config(), pipeline=pipeline, store=ExamStore()))

    response = client.post("/api/soap/regenerate", json={"transcript": "t"})

    assert response.json()["reason"] == "quota_exhausted"


def test_a_parse_error_carrying_the_raw_reply_leaks_none_of_it(make_config, caplog):
    # NoteParsingError.raw_text holds the model's reply, which is note text. The 502 body is
    # shown on screen by both clients, and app.py logs provider failures into the backend log
    # file, which is forwarded as diagnostic_log events -- so neither may ever carry it.
    error = NoteParsingError(
        "model did not return valid JSON: Expecting ',' delimiter: line 1 column 154",
        raw_text='{"patients": [{"subjective": "V x3 since yesterday AM. Bella off food.',
    )
    pipeline = FakePipeline(note=_note(), transcript="t", note_error=error)
    client = TestClient(create_app(config=make_config(), pipeline=pipeline, store=ExamStore()))

    # /api/soap answers a note-gen failure with 202 (the transcript is saved, the note is
    # pending), so regenerate is the route that actually renders a 502 here.
    with caplog.at_level(logging.WARNING):
        response = client.post("/api/soap/regenerate", json={"transcript": "t"})

    assert response.status_code == 502
    assert response.json() == {"error": "note generation failed (NoteParsingError)"}
    for text in [response.text, caplog.text]:
        assert "Bella" not in text
        assert "V x3" not in text
        assert "patients" not in text



# --- several animals in one recording -----------------------------------------

BELLA = SoapNote(subjective="s1", objective="o1", assessment="a1", plan="p1", patient_name="Bella")
MAX = SoapNote(subjective="s2", objective="o2", assessment="a2", plan="p2", patient_name="Max")


def test_create_soap_note_persists_every_patient_and_returns_the_first(make_config):
    store = ExamStore()
    pipeline = FakePipeline(notes=[BELLA, MAX], transcript="two dogs today")
    client = TestClient(create_app(config=make_config(), pipeline=pipeline, store=store))

    response = client.post("/api/soap", content=b"RIFF....")

    assert response.status_code == 200
    assert response.json()["patient_name"] == "Bella"
    [appointment] = store.list_appointments()
    assert appointment.transcript == "two dogs today"
    assert [(e.patient_name, e.plan) for e in appointment.exams] == [("Bella", "p1"), ("Max", "p2")]
    assert appointment.exams[0].id == response.json()["id"]


def test_complete_note_fills_the_pending_exam_with_the_first_patient_and_adds_the_rest(
    make_config,
):
    store = ExamStore()
    pending = store.add(
        SoapNote("", "", "", ""), transcript="two dogs today", note_pending=True
    )
    pipeline = FakePipeline(notes=[BELLA, MAX])
    client = TestClient(create_app(config=make_config(), pipeline=pipeline, store=store))

    response = client.post(f"/api/exams/{pending.id}/note")

    assert response.status_code == 200
    assert response.json()["id"] == pending.id
    assert response.json()["patient_name"] == "Bella"
    [appointment] = store.list_appointments()
    assert [(e.patient_name, e.note_pending) for e in appointment.exams] == [
        ("Bella", False),
        ("Max", False),
    ]
    assert appointment.exams[1].transcript == "two dogs today"


def test_complete_note_adds_no_patients_when_the_exam_was_already_complete(make_config):
    # Idempotent: a retry after completion must not duplicate the extra animals.
    store = ExamStore()
    pending = store.add(
        SoapNote("", "", "", ""), transcript="two dogs today", note_pending=True
    )
    pipeline = FakePipeline(notes=[BELLA, MAX])
    client = TestClient(create_app(config=make_config(), pipeline=pipeline, store=store))

    client.post(f"/api/exams/{pending.id}/note")
    client.post(f"/api/exams/{pending.id}/note")

    assert len(store.list()) == 2


def test_complete_note_adds_no_patients_when_the_vet_saved_an_edit_meanwhile(make_config):
    # The vet filled the note in by hand while generation ran: their edit wins
    # and the generated notes (for every animal) are dropped.
    store = ExamStore()
    pending = store.add(
        SoapNote("", "", "", ""), transcript="two dogs today", note_pending=True
    )

    class EditDuringGeneration(FakePipeline):
        def generate_from_transcript(self, transcript):
            store.update(
                pending.id, subjective="vet", objective="vet", assessment="vet",
                plan="vet", transcript=transcript,
            )
            return super().generate_from_transcript(transcript)

    pipeline = EditDuringGeneration(notes=[BELLA, MAX])
    client = TestClient(create_app(config=make_config(), pipeline=pipeline, store=store))

    response = client.post(f"/api/exams/{pending.id}/note")

    assert response.json()["plan"] == "vet"
    assert len(store.list()) == 1


def test_regenerate_returns_every_patient(make_config):
    pipeline = FakePipeline(notes=[BELLA, MAX])
    client = TestClient(create_app(config=make_config(), pipeline=pipeline))

    body = client.post("/api/soap/regenerate", json={"transcript": "two dogs"}).json()

    assert [p["patient_name"] for p in body["patients"]] == ["Bella", "Max"]
    assert body["plan"] == "p1"


def test_health_answers_200_without_auth_for_the_phones_reachability_check(make_config):
    # Called before every phone upload. It must not need the key (a wrong key still
    # means the backend is up) and must say nothing beyond "ok".
    app = create_app(config=make_config(backend_api_key="secret"), pipeline=FakePipeline())
    client = TestClient(app)

    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
