from unittest.mock import MagicMock

import pytest

from vet_soap_notetaker import ui_strings
from vet_soap_notetaker.api_client import (
    ApiClientError,
    Appointment,
    BackendUnreachableError,
    Exam,
    NoSpeechError,
    NotePendingError,
    SoapNote,
)
from vet_soap_notetaker.pipeline import Pipeline, PipelineState


def make_pipeline(**overrides):
    defaults = dict(
        recorder=MagicMock(),
        api_client=MagicMock(),
        injector=MagicMock(),
        on_flyout_needed=MagicMock(),
    )
    defaults.update(overrides)
    return Pipeline(**defaults), defaults


def test_toggle_recording_from_idle_starts_recording():
    pipeline, deps = make_pipeline()

    pipeline.toggle_recording()

    deps["recorder"].start.assert_called_once()
    assert pipeline.state == PipelineState.RECORDING


def test_toggle_recording_from_recording_stops_and_injects_successfully():
    soap_note = SoapNote(
        subjective="sub", objective="obj", assessment="assess", plan="plan"
    )
    recorder = MagicMock(
        save_wav=MagicMock(side_effect=lambda path: path.write_bytes(b"fake-wav"))
    )
    deps_overrides = dict(
        recorder=recorder,
        api_client=MagicMock(generate_soap_note=MagicMock(return_value=soap_note)),
        injector=MagicMock(inject=MagicMock(return_value=True)),
    )
    pipeline, deps = make_pipeline(**deps_overrides)
    pipeline.state = PipelineState.RECORDING

    pipeline.toggle_recording()

    deps["recorder"].stop.assert_called_once()
    deps["recorder"].save_wav.assert_called_once()
    deps["api_client"].generate_soap_note.assert_called_once()
    deps["injector"].inject.assert_called_once()
    deps["on_flyout_needed"].assert_not_called()
    assert pipeline.state == PipelineState.IDLE


def test_toggle_recording_from_recording_calls_flyout_when_injection_fails():
    soap_note = SoapNote(
        subjective="sub", objective="obj", assessment="assess", plan="plan"
    )
    recorder = MagicMock(
        save_wav=MagicMock(side_effect=lambda path: path.write_bytes(b"fake-wav"))
    )
    deps_overrides = dict(
        recorder=recorder,
        api_client=MagicMock(generate_soap_note=MagicMock(return_value=soap_note)),
        injector=MagicMock(inject=MagicMock(return_value=False)),
    )
    pipeline, deps = make_pipeline(**deps_overrides)
    pipeline.state = PipelineState.RECORDING

    pipeline.toggle_recording()

    deps["on_flyout_needed"].assert_called_once()
    called_text = deps["on_flyout_needed"].call_args[0][0]
    assert "SUBJECTIVE: sub" in called_text
    assert "PLAN: plan" in called_text
    assert pipeline.state == PipelineState.IDLE


def test_toggle_recording_is_noop_while_processing():
    pipeline, deps = make_pipeline()
    pipeline.state = PipelineState.PROCESSING

    pipeline.toggle_recording()

    deps["recorder"].start.assert_not_called()
    deps["recorder"].stop.assert_not_called()
    assert pipeline.state == PipelineState.PROCESSING


def test_toggle_recording_saves_audio_and_reports_error_when_backend_fails(tmp_path):
    recorder = MagicMock(
        save_wav=MagicMock(side_effect=lambda path: path.write_bytes(b"fake-wav-bytes"))
    )
    on_error = MagicMock()
    recordings_dir = tmp_path / "recordings"
    deps_overrides = dict(
        recorder=recorder,
        api_client=MagicMock(
            generate_soap_note=MagicMock(
                side_effect=ApiClientError("backend unreachable")
            )
        ),
        on_error=on_error,
        recordings_dir=recordings_dir,
    )
    pipeline, deps = make_pipeline(**deps_overrides)
    pipeline.state = PipelineState.RECORDING

    pipeline.toggle_recording()

    deps["recorder"].stop.assert_called_once()
    deps["injector"].inject.assert_not_called()
    deps["on_flyout_needed"].assert_not_called()
    on_error.assert_called_once()
    message = on_error.call_args[0][0]
    assert "backend unreachable" in message
    assert pipeline.state == PipelineState.IDLE

    saved_files = list(recordings_dir.glob("failed_*.wav"))
    assert len(saved_files) == 1
    assert saved_files[0].read_bytes() == b"fake-wav-bytes"
    assert str(saved_files[0]) in message


def test_toggle_recording_enqueues_audio_to_offline_queue_on_backend_failure(tmp_path):
    recorder = MagicMock(
        save_wav=MagicMock(side_effect=lambda path: path.write_bytes(b"fake-wav-bytes"))
    )
    offline_queue = MagicMock()
    deps_overrides = dict(
        recorder=recorder,
        api_client=MagicMock(
            generate_soap_note=MagicMock(side_effect=ApiClientError("backend unreachable"))
        ),
        recordings_dir=tmp_path / "recordings",
        offline_queue=offline_queue,
    )
    pipeline, deps = make_pipeline(**deps_overrides)
    pipeline.state = PipelineState.RECORDING

    pipeline.toggle_recording()

    offline_queue.enqueue.assert_called_once_with(b"fake-wav-bytes")
    assert pipeline.state == PipelineState.IDLE


def test_toggle_recording_reports_every_state_transition_via_on_state_change():
    soap_note = SoapNote(
        subjective="sub", objective="obj", assessment="assess", plan="plan"
    )
    recorder = MagicMock(
        save_wav=MagicMock(side_effect=lambda path: path.write_bytes(b"fake-wav"))
    )
    on_state_change = MagicMock()
    deps_overrides = dict(
        recorder=recorder,
        api_client=MagicMock(generate_soap_note=MagicMock(return_value=soap_note)),
        injector=MagicMock(inject=MagicMock(return_value=True)),
        on_state_change=on_state_change,
    )
    pipeline, deps = make_pipeline(**deps_overrides)

    pipeline.toggle_recording()
    pipeline.toggle_recording()

    assert [call.args[0] for call in on_state_change.call_args_list] == [
        PipelineState.RECORDING,
        PipelineState.PROCESSING,
        PipelineState.IDLE,
    ]


def test_toggle_recording_does_not_crash_when_on_error_not_provided(tmp_path):
    recorder = MagicMock(
        save_wav=MagicMock(side_effect=lambda path: path.write_bytes(b"fake-wav-bytes"))
    )
    deps_overrides = dict(
        recorder=recorder,
        api_client=MagicMock(
            generate_soap_note=MagicMock(side_effect=ApiClientError("timed out"))
        ),
        recordings_dir=tmp_path / "recordings",
    )
    pipeline, deps = make_pipeline(**deps_overrides)
    pipeline.state = PipelineState.RECORDING

    pipeline.toggle_recording()

    assert pipeline.state == PipelineState.IDLE


def test_toggle_recording_while_processing_reports_busy_instead_of_doing_nothing():
    # A long exam can take minutes to process; a hotkey press meanwhile can't
    # start a new recording, but the vet must be told why nothing happened.
    on_busy = MagicMock()
    pipeline, deps = make_pipeline(on_busy=on_busy)
    pipeline.state = PipelineState.PROCESSING

    pipeline.toggle_recording()

    on_busy.assert_called_once_with()
    deps["recorder"].start.assert_not_called()
    assert pipeline.state == PipelineState.PROCESSING


def test_toggle_recording_does_not_report_busy_outside_processing():
    on_busy = MagicMock()
    pipeline, _ = make_pipeline(on_busy=on_busy)

    pipeline.toggle_recording()  # IDLE -> RECORDING

    on_busy.assert_not_called()


def _recording_pipeline(tmp_path, api_client, **overrides):
    recorder = MagicMock(
        save_wav=MagicMock(side_effect=lambda path: path.write_bytes(b"fake-wav-bytes"))
    )
    deps_overrides = dict(
        recorder=recorder,
        api_client=api_client,
        recordings_dir=tmp_path / "recordings",
        offline_queue=MagicMock(),
        on_error=MagicMock(),
    )
    deps_overrides.update(overrides)
    pipeline, deps = make_pipeline(**deps_overrides)
    pipeline.state = PipelineState.RECORDING
    return pipeline, deps


def test_note_pending_is_queued_by_exam_id_right_away_not_reuploaded(tmp_path):
    # 202: the backend saved the transcript but note generation failed. Hand the
    # exam to the offline queue immediately and go back to IDLE -- retrying the
    # note inline would add a whole provider timeout (minutes) to the vet's wait.
    api_client = MagicMock(
        generate_soap_note=MagicMock(side_effect=NotePendingError("exam-123")),
    )
    pipeline, deps = _recording_pipeline(tmp_path, api_client)

    pipeline.toggle_recording()

    api_client.complete_note.assert_not_called()
    deps["offline_queue"].enqueue_note_completion.assert_called_once_with("exam-123")
    deps["offline_queue"].enqueue.assert_not_called()
    deps["on_error"].assert_called_once_with(ui_strings.NOTE_PENDING_MESSAGE)
    deps["injector"].inject.assert_not_called()
    # The transcript is safe on the backend, so the audio isn't archived.
    assert list((tmp_path / "recordings").glob("*.wav")) == []
    assert pipeline.state == PipelineState.IDLE


def test_note_pending_without_an_offline_queue_still_returns_to_idle(tmp_path):
    api_client = MagicMock(
        generate_soap_note=MagicMock(side_effect=NotePendingError("exam-123")),
    )
    pipeline, deps = _recording_pipeline(tmp_path, api_client, offline_queue=None)

    pipeline.toggle_recording()

    deps["on_error"].assert_called_once_with(ui_strings.NOTE_PENDING_MESSAGE)
    assert pipeline.state == PipelineState.IDLE


def test_no_speech_keeps_the_audio_but_never_queues_it_for_retry(tmp_path):
    # 422: the backend heard nothing. Re-sending the same audio would fail the
    # same way every 60s (and pay for transcription each time), so it isn't
    # queued -- but the WAV is still archived, so nothing is lost.
    api_client = MagicMock(generate_soap_note=MagicMock(side_effect=NoSpeechError("no speech")))
    pipeline, deps = _recording_pipeline(tmp_path, api_client)

    pipeline.toggle_recording()

    deps["offline_queue"].enqueue.assert_not_called()
    [saved] = list((tmp_path / "recordings").glob("failed_*.wav"))
    deps["on_error"].assert_called_once_with(ui_strings.NO_SPEECH_MESSAGE.format(path=saved))
    assert "No speech was heard" in deps["on_error"].call_args[0][0]
    deps["injector"].inject.assert_not_called()
    assert pipeline.state == PipelineState.IDLE


# --- one recording, several animals ------------------------------------------


def _appointment_with(count):
    return Appointment(
        id="appt-1",
        created_at="2026-11-25T09:00:00+00:00",
        transcript="t",
        status="complete",
        exams=[
            Exam(
                id=f"exam-{i}", created_at="", subjective="s", objective="o",
                assessment="a", plan="p", transcript="t", appointment_id="appt-1",
            )
            for i in range(1, count + 1)
        ],
    )


def _recorded(api_client, injector=None, **overrides):
    recorder = MagicMock(save_wav=MagicMock(side_effect=lambda path: path.write_bytes(b"wav")))
    pipeline, deps = make_pipeline(
        recorder=recorder,
        api_client=api_client,
        injector=injector or MagicMock(inject=MagicMock(return_value=True)),
        on_appointment_ready=MagicMock(),
        **overrides,
    )
    pipeline.state = PipelineState.RECORDING
    pipeline.toggle_recording()
    return pipeline, deps


def _named_note(name="Bella"):
    return SoapNote(
        "s", "o", "a", "p", exam_id="exam-1", patient_name=name, appointment_id="appt-1"
    )


def test_a_recording_with_several_animals_opens_the_appointment_instead_of_pasting():
    api_client = MagicMock(
        generate_soap_note=MagicMock(return_value=_named_note()),
        get_appointment=MagicMock(return_value=_appointment_with(2)),
    )

    pipeline, deps = _recorded(api_client)

    api_client.get_appointment.assert_called_once_with("appt-1")
    deps["injector"].inject.assert_not_called()
    deps["on_flyout_needed"].assert_not_called()
    deps["on_appointment_ready"].assert_called_once_with("appt-1", "exam-1")
    assert pipeline.state == PipelineState.IDLE
    assert pipeline.last_appointment_id == "appt-1"
    assert pipeline.last_animal_count == 2


def test_a_recording_with_one_animal_still_pastes():
    api_client = MagicMock(
        generate_soap_note=MagicMock(return_value=_named_note()),
        get_appointment=MagicMock(return_value=_appointment_with(1)),
    )

    pipeline, deps = _recorded(api_client)

    deps["injector"].inject.assert_called_once()
    deps["on_appointment_ready"].assert_not_called()
    assert pipeline.last_animal_count == 1
    assert pipeline.state == PipelineState.IDLE


def test_a_failed_animal_lookup_falls_back_to_pasting_the_note():
    # The count is a nicety: a lookup that fails must never lose the note.
    api_client = MagicMock(
        generate_soap_note=MagicMock(return_value=_named_note()),
        get_appointment=MagicMock(side_effect=BackendUnreachableError("down")),
    )

    pipeline, deps = _recorded(api_client)

    deps["injector"].inject.assert_called_once()
    deps["on_appointment_ready"].assert_not_called()
    assert pipeline.last_animal_count is None
    assert pipeline.state == PipelineState.IDLE


def test_a_note_without_an_appointment_id_skips_the_lookup():
    # An older backend sends no appointment id.
    api_client = MagicMock(
        generate_soap_note=MagicMock(return_value=SoapNote("s", "o", "a", "p"))
    )

    pipeline, deps = _recorded(api_client)

    api_client.get_appointment.assert_not_called()
    deps["injector"].inject.assert_called_once()


def test_a_refused_paste_shows_the_flyout_with_the_pet_name():
    api_client = MagicMock(
        generate_soap_note=MagicMock(return_value=_named_note("Bella")),
        get_appointment=MagicMock(return_value=_appointment_with(1)),
    )

    pipeline, deps = _recorded(api_client, injector=MagicMock(inject=MagicMock(return_value=False)))

    text, name = deps["on_flyout_needed"].call_args[0]
    assert "SUBJECTIVE: s" in text
    assert "Bella" not in text
    assert name == "Bella"
    assert pipeline.last_patient_name == "Bella"


# --- per-box placement on the hotkey's automatic paste --------------------------


def _recorded_pipeline(soap_note, injector, **overrides):
    recorder = MagicMock(
        save_wav=MagicMock(side_effect=lambda path: path.write_bytes(b"fake-wav"))
    )
    pipeline, deps = make_pipeline(
        recorder=recorder,
        api_client=MagicMock(generate_soap_note=MagicMock(return_value=soap_note)),
        injector=injector,
        **overrides,
    )
    pipeline.state = PipelineState.RECORDING
    return pipeline, deps


def test_a_calibrated_hotkey_note_is_placed_per_box():
    calibration = object()  # opaque: the pipeline only passes it through
    injector = MagicMock(inject_calibrated=MagicMock(return_value=True))
    pipeline, deps = _recorded_pipeline(
        SoapNote("sub", "obj", "assess", "plan"), injector, get_calibration=lambda: calibration
    )

    pipeline.toggle_recording()

    injector.inject.assert_not_called()
    fields, passed_calibration, fallback_text = injector.inject_calibrated.call_args.args
    assert fields == [
        ("subjective", "sub"),
        ("objective", "obj"),
        ("assessment", "assess"),
        ("plan", "plan"),
    ]
    assert passed_calibration is calibration
    assert fallback_text == "SUBJECTIVE: sub\nOBJECTIVE: obj\nASSESSMENT: assess\nPLAN: plan"
    deps["on_flyout_needed"].assert_not_called()
    assert pipeline.state == PipelineState.IDLE


def test_the_calibration_is_read_when_the_note_lands():
    # Recalibrating (or saving Settings) mid-recording applies to this note.
    current = {"value": None}
    injector = MagicMock(inject_calibrated=MagicMock(return_value=True))
    pipeline, _ = _recorded_pipeline(
        SoapNote("s", "o", "a", "p"), injector, get_calibration=lambda: current["value"]
    )
    current["value"] = "new calibration"

    pipeline.toggle_recording()

    assert injector.inject_calibrated.call_args.args[1] == "new calibration"


def test_an_uncalibrated_hotkey_note_is_still_one_block():
    injector = MagicMock(inject=MagicMock(return_value=True))
    pipeline, _ = _recorded_pipeline(
        SoapNote("s", "o", "a", "p"), injector, get_calibration=lambda: None
    )

    pipeline.toggle_recording()

    injector.inject.assert_called_once()
    injector.inject_calibrated.assert_not_called()


def test_a_refused_calibrated_hotkey_note_shows_the_flyout():
    injector = MagicMock(inject_calibrated=MagicMock(return_value=False))
    pipeline, deps = _recorded_pipeline(
        SoapNote("s", "o", "a", "p", patient_name="Bella"),
        injector,
        get_calibration=lambda: object(),
    )

    pipeline.toggle_recording()

    deps["on_flyout_needed"].assert_called_once()
    assert deps["on_flyout_needed"].call_args.args[1] == "Bella"
    assert pipeline.state == PipelineState.IDLE


def test_a_calibrated_several_animal_recording_still_opens_history_without_pasting():
    soap_note = SoapNote("s", "o", "a", "p", exam_id="e1", appointment_id="appt-1")
    api_client = MagicMock(
        generate_soap_note=MagicMock(return_value=soap_note),
        get_appointment=MagicMock(return_value=MagicMock(exams=[1, 2])),
    )
    injector = MagicMock()
    on_appointment_ready = MagicMock()
    recorder = MagicMock(
        save_wav=MagicMock(side_effect=lambda path: path.write_bytes(b"fake-wav"))
    )
    pipeline, _ = make_pipeline(
        recorder=recorder,
        api_client=api_client,
        injector=injector,
        on_appointment_ready=on_appointment_ready,
        get_calibration=lambda: object(),
    )
    pipeline.state = PipelineState.RECORDING

    pipeline.toggle_recording()

    on_appointment_ready.assert_called_once_with("appt-1", "e1")
    injector.inject.assert_not_called()
    injector.inject_calibrated.assert_not_called()


@pytest.mark.parametrize(
    ("reason", "retry_after", "expected"),
    [
        ("rate_limited", 45, "Try again in about 45 seconds"),
        ("rate_limited", None, "Try again in about 60 seconds"),
        ("quota_exhausted", None, "midnight Pacific"),
        ("overloaded", 30, "Try again in about 30 seconds"),
    ],
)
def test_a_busy_service_is_reported_in_plain_words(tmp_path, reason, retry_after, expected):
    # The vet used to get `SOAP Generation Failed: backend returned 502: {"error": ...}` with
    # the JSON braces on screen. The wording is chosen from the status and reason instead,
    # and a daily quota must never be told to try again shortly.
    recorder = MagicMock(
        save_wav=MagicMock(side_effect=lambda path: path.write_bytes(b"fake-wav-bytes"))
    )
    offline_queue = MagicMock()
    error = ApiClientError(
        'backend returned 503: {"error": "x"}',
        status=503,
        reason=reason,
        retry_after=retry_after,
    )
    recordings_dir = tmp_path / "recordings"
    pipeline, deps = make_pipeline(
        recorder=recorder,
        api_client=MagicMock(generate_soap_note=MagicMock(side_effect=error)),
        on_error=MagicMock(),
        recordings_dir=recordings_dir,
        offline_queue=offline_queue,
    )
    pipeline.state = PipelineState.RECORDING

    pipeline.toggle_recording()

    message = deps["on_error"].call_args[0][0]
    assert expected in message
    # None of the machinery, and none of the body.
    assert "503" not in message and "{" not in message
    # The recording is still kept and still queued, which is what makes the message's
    # reassurance true.
    assert len(list(recordings_dir.glob("failed_*.wav"))) == 1
    offline_queue.enqueue.assert_called_once()
    assert pipeline.state == PipelineState.IDLE


def test_an_ordinary_backend_error_keeps_its_existing_wording(tmp_path):
    # Only the busy statuses change. A 502 from an unreachable provider still names what
    # happened and where the audio went, because "wait a moment" would be a lie.
    recorder = MagicMock(
        save_wav=MagicMock(side_effect=lambda path: path.write_bytes(b"fake-wav-bytes"))
    )
    error = ApiClientError("backend returned 502: upstream provider unreachable", status=502)
    pipeline, deps = make_pipeline(
        recorder=recorder,
        api_client=MagicMock(generate_soap_note=MagicMock(side_effect=error)),
        on_error=MagicMock(),
        recordings_dir=tmp_path / "recordings",
    )
    pipeline.state = PipelineState.RECORDING

    pipeline.toggle_recording()

    message = deps["on_error"].call_args[0][0]
    assert "SOAP Generation Failed" in message
    assert "upstream provider unreachable" in message
