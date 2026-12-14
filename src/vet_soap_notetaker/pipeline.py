import enum
import logging
import re
import tempfile
import time
from datetime import datetime
from pathlib import Path

from vet_soap_notetaker import ui_strings
from vet_soap_notetaker.analytics import NullAnalytics, injection_properties
from vet_soap_notetaker.api_client import (
    ApiClientError,
    BackendUnreachableError,
    NoSpeechError,
    NotePendingError,
    SoapNote,
)
from vet_soap_notetaker.avimark_calibration import SOAP_SECTIONS
from vet_soap_notetaker.paths import get_appdata_base_dir

logger = logging.getLogger("vet_soap_notetaker.pipeline")


class PipelineState(enum.Enum):
    IDLE = "idle"
    RECORDING = "recording"
    PROCESSING = "processing"


def format_soap_text(soap_note) -> str:
    return (
        f"SUBJECTIVE: {soap_note.subjective}\n"
        f"OBJECTIVE: {soap_note.objective}\n"
        f"ASSESSMENT: {soap_note.assessment}\n"
        f"PLAN: {soap_note.plan}"
    )


_SOAP_TEXT = re.compile(
    r"SUBJECTIVE: (.*?)\nOBJECTIVE: (.*?)\nASSESSMENT: (.*?)\nPLAN: (.*)", re.DOTALL
)


def parse_soap_text(text):
    """The inverse of ``format_soap_text``: a SoapNote with the four sections, or
    None when the headers aren't all there in order (the vet edited them away in
    the flyout). ``format_soap_text(parse_soap_text(t)) == t`` whenever it parses,
    so a single-block paste of the parsed note is exactly the text shown."""
    match = _SOAP_TEXT.fullmatch(text)
    if match is None:
        return None
    return SoapNote(*match.groups())


def section_fields(note):
    """The SOAP note as ordered (section, text) pairs for per-box injection."""
    return [(section, getattr(note, section)) for section in SOAP_SECTIONS]


def animal_count(api_client, soap_note):
    """How many animals the recording behind ``soap_note`` covers, or None when
    that can't be told (an older backend sends no appointment id, or the lookup
    failed). None means "treat it as the one note we have" -- the count only
    decides between pasting and opening History, so a failed lookup must never
    lose or hold up the note."""
    if not soap_note.appointment_id:
        return None
    try:
        return len(api_client.get_appointment(soap_note.appointment_id).exams)
    except ApiClientError as exc:
        logger.warning("could not count the animals in the appointment (%s)", type(exc).__name__)
        return None


class Pipeline:
    def __init__(
        self,
        recorder,
        api_client,
        injector,
        on_flyout_needed,
        on_error=None,
        on_appointment_ready=None,
        recordings_dir=None,
        offline_queue=None,
        on_state_change=None,
        on_busy=None,
        analytics=None,
        clock=time.monotonic,
        get_calibration=None,
    ):
        self.recorder = recorder
        self.api_client = api_client
        self.injector = injector
        self.on_flyout_needed = on_flyout_needed
        self.on_error = on_error or (lambda message: None)
        # Called with (appointment_id, exam_id) instead of pasting when the
        # recording covers several animals: one paste can only fill one chart,
        # so the vet picks each animal's note in History.
        self.on_appointment_ready = on_appointment_ready or (lambda appointment_id, exam_id: None)
        # Share one data root with history/ and queue/ (%APPDATA%\Vet Soap Notetaker on
        # Windows, ~/.vetscribe elsewhere) so all Vet Soap Notetaker data lives together.
        self.recordings_dir = Path(recordings_dir) if recordings_dir else (
            get_appdata_base_dir() / "recordings"
        )
        self.offline_queue = offline_queue
        self.on_state_change = on_state_change or (lambda state: None)
        # Called when the hotkey is pressed mid-PROCESSING, which can't start a
        # new recording -- so the vet is told why instead of getting a silent
        # no-op. Purely a notice: the state machine is unchanged.
        self.on_busy = on_busy or (lambda: None)
        # Metadata-only usage events: timings, outcomes, how the note landed.
        self.analytics = analytics or NullAnalytics()
        self._clock = clock
        # The live AVImark box calibration (None = uncalibrated), read when a note
        # lands so recalibrating applies without a restart.
        self.get_calibration = get_calibration or (lambda: None)
        self._recording_started_at = None
        self.state = PipelineState.IDLE
        self.last_soap_text = None
        # The last recording's pet, appointment and animal count, so the tray's
        # "Open Last SOAP Note" can open History on a several-animal recording.
        self.last_patient_name = None
        self.last_appointment_id = None
        self.last_animal_count = None

    def _transition(self, new_state):
        self.state = new_state
        self.on_state_change(new_state)

    def toggle_recording(self):
        if self.state == PipelineState.IDLE:
            logger.info("recording started")
            self.recorder.start()
            self._recording_started_at = self._clock()
            self.analytics.capture("recording_started")
            self._transition(PipelineState.RECORDING)
        elif self.state == PipelineState.RECORDING:
            logger.info("recording stopped, processing")
            self._stop_and_process()
        elif self.state == PipelineState.PROCESSING:
            logger.info("hotkey pressed while the previous note is still processing")
            self.analytics.capture("hotkey_while_busy")
            self.on_busy()

    def _stop_and_process(self):
        self._transition(PipelineState.PROCESSING)
        self.recorder.stop()
        stopped_at = self._clock()
        started_at = self._recording_started_at
        recording_ms = int((stopped_at - started_at) * 1000) if started_at is not None else None
        self.analytics.capture("recording_stopped", {"recording_ms": recording_ms})

        with tempfile.TemporaryDirectory() as tmp_dir:
            wav_path = Path(tmp_dir) / "recording.wav"
            self.recorder.save_wav(wav_path)
            audio_bytes = wav_path.read_bytes()

        logger.info("sending %d bytes of audio to backend", len(audio_bytes))
        try:
            soap_note = self.api_client.generate_soap_note(
                audio_bytes, audio_duration_ms=recording_ms
            )
        except NotePendingError as exc:
            self._report_failure(exc, stopped_at, recording_ms)
            # The backend transcribed and saved this recording but couldn't write
            # the note. The offline queue finishes that exam from its saved
            # transcript, in the background (it runs a pass right away) -- never
            # re-upload, which would transcribe again and leave a duplicate exam.
            # Not retried inline: when the provider is down that would add a
            # whole provider timeout to the vet's wait. The audio isn't archived;
            # the transcript is safe on the backend. Caught before
            # ApiClientError, which it subclasses.
            logger.warning("note for exam %s pending; queued for completion", exc.exam_id)
            if self.offline_queue is not None:
                self.offline_queue.enqueue_note_completion(exc.exam_id)
            self.on_error(ui_strings.NOTE_PENDING_MESSAGE)
            self._transition(PipelineState.IDLE)
            return
        except NoSpeechError as exc:
            # 422: nothing was said. Archive the WAV (no data loss) but don't
            # queue it -- re-sending the same audio would fail the same way and
            # pay for transcription every pass. Caught before ApiClientError,
            # which it subclasses.
            self._report_failure(exc, stopped_at, recording_ms)
            saved_path = self._save_failed_audio(audio_bytes)
            logger.warning("backend heard no speech (audio saved to %s)", saved_path)
            self.on_error(ui_strings.NO_SPEECH_MESSAGE.format(path=saved_path))
            self._transition(PipelineState.IDLE)
            return
        except ApiClientError as exc:
            self._report_failure(exc, stopped_at, recording_ms)
            saved_path = self._save_failed_audio(audio_bytes)
            logger.error("SOAP generation failed: %s (audio saved to %s)", exc, saved_path)
            if self.offline_queue is not None:
                self.offline_queue.enqueue(audio_bytes)
            # A service that is merely busy gets plain words and a wait that is true,
            # rather than the status and the response body: see ui_strings. The archive
            # and the queueing above are what make its reassurance honest.
            busy = ui_strings.service_busy_message(exc)
            self.on_error(
                busy
                or f"SOAP Generation Failed: {exc}. Raw audio saved locally to {saved_path}."
            )
            self._transition(PipelineState.IDLE)
            return

        soap_text = format_soap_text(soap_note)
        count = animal_count(self.api_client, soap_note)
        self.last_soap_text = soap_text
        self.last_patient_name = soap_note.patient_name
        self.last_appointment_id = soap_note.appointment_id
        self.last_animal_count = count
        logger.info("SOAP note generated successfully (%s animal(s))", count or "unknown number of")
        self.analytics.capture(
            "note_ready",
            {
                "exam_id": soap_note.exam_id,
                "wait_ms": int((self._clock() - stopped_at) * 1000),
                "recording_ms": recording_ms,
                "via_offline_queue": False,
                "animal_count": count,
            },
        )

        # No local history save here: the backend already persisted this exam
        # when generate_soap_note() posted the audio, and the History window
        # reads that shared record so it syncs across every device.

        if count is not None and count > 1:
            logger.info("recording has several animals; opening History instead of pasting")
            self.on_appointment_ready(soap_note.appointment_id, soap_note.exam_id)
            self._transition(PipelineState.IDLE)
            return

        calibration = self.get_calibration()
        logger.info(
            "attempting to inject SOAP note into AVImark (%s)",
            "per box" if calibration is not None else "single block",
        )
        if calibration is not None:
            # Per box, like History; AVImark must already be in front (same guard
            # as inject()), and an unresolvable box degrades to one block.
            injected = self.injector.inject_calibrated(
                section_fields(soap_note), calibration, soap_text
            )
        else:
            injected = self.injector.inject(soap_text)
        logger.info("AVImark injection %s", "done" if injected else "refused, showing flyout")
        self.analytics.capture(
            "injection_completed",
            injection_properties(
                "hotkey",
                self.injector.last_result,
                injected,
                calibrated=calibration is not None,
                fallback_flyout_shown=not injected,
                exam_id=soap_note.exam_id,
                box_report=self.injector.last_box_report if calibration is not None else None,
            ),
        )
        if not injected:
            self.on_flyout_needed(soap_text, soap_note.patient_name)

        self._transition(PipelineState.IDLE)
        logger.info("done, back to idle")

    def _report_failure(self, exc, stopped_at, recording_ms):
        # The error's type only, never its message (it carries backend bodies).
        if isinstance(exc, NotePendingError):
            outcome = "note_pending"
        elif isinstance(exc, NoSpeechError):
            outcome = "no_speech"
        elif isinstance(exc, BackendUnreachableError):
            outcome = "backend_unreachable"
        else:
            outcome = "backend_error"
        self.analytics.capture(
            "note_failed",
            {
                "outcome": outcome,
                "error_type": type(exc).__name__,
                "exam_id": getattr(exc, "exam_id", None),
                "wait_ms": int((self._clock() - stopped_at) * 1000),
                "recording_ms": recording_ms,
                "queued": self.offline_queue is not None and not isinstance(exc, NoSpeechError),
            },
        )

    def _save_failed_audio(self, audio_bytes):
        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        path = self.recordings_dir / f"failed_{timestamp}.wav"
        path.write_bytes(audio_bytes)
        return path
