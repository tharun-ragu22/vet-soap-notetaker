import logging
import threading
import time
from dataclasses import replace
from unittest.mock import MagicMock

from vet_soap_notetaker.api_client import (
    ApiClient,
    Appointment,
    Exam,
    ExamDraft,
    PatientNote,
    SoapNote,
)
from vet_soap_notetaker.audio_recorder import AudioRecorder
from vet_soap_notetaker.avimark_injector import AvimarkInjector
from vet_soap_notetaker.config import Config
from vet_soap_notetaker.icon_art import STATUS_SAMPLE
from vet_soap_notetaker.main import build_app, follow_active_avimark, keep_window_foreground
from vet_soap_notetaker import ui_strings
from vet_soap_notetaker.pipeline import PipelineState

import pytest


@pytest.fixture(autouse=True)
def _no_real_splash(mocker):
    # Opening History shows a real Tk splash; these tests drive build_app with a
    # MagicMock root, so keep it a mock unless a test patches it itself.
    mocker.patch("vet_soap_notetaker.main.LoadingWindow").return_value.cancelled = False
    # History's fetch runs on a worker thread in the app; run it inline here.
    mocker.patch(
        "vet_soap_notetaker.main._load_in_background",
        side_effect=lambda tk_root, load, on_loaded, on_failed: on_loaded(load()),
    )


def test_follow_active_avimark_tracks_until_window_closes():
    tk_root = MagicMock()
    injector = MagicMock()
    window = MagicMock()
    # winfo_exists: still open on the first tick, gone on the second.
    window.winfo_exists.side_effect = [True, False]

    follow_active_avimark(tk_root, injector, window, interval_ms=10)

    # The loop arms itself on the Tk event loop rather than running inline.
    tk_root.after.assert_called_once()
    injector.track_active_window.assert_not_called()

    # Fire the first scheduled tick: window is open, so re-capture and re-arm.
    _, first_tick = tk_root.after.call_args[0]
    first_tick()
    injector.track_active_window.assert_called_once()
    assert tk_root.after.call_count == 2

    # Fire the second tick: window is gone, so stop -- no further tracking.
    _, second_tick = tk_root.after.call_args[0]
    second_tick()
    injector.track_active_window.assert_called_once()
    assert tk_root.after.call_count == 2


def test_keep_window_foreground_reasserts_topmost_until_window_closes():
    tk_root = MagicMock()
    window = MagicMock()
    # winfo_exists: still open on the first tick, gone on the second.
    window.winfo_exists.side_effect = [True, False]

    keep_window_foreground(tk_root, window, interval_ms=10)

    # Arms on the Tk event loop rather than lifting inline.
    tk_root.after.assert_called_once()
    window.lift.assert_not_called()

    # First tick: window open, so re-assert topmost + lift and re-arm.
    _, first_tick = tk_root.after.call_args[0]
    first_tick()
    window.attributes.assert_called_with("-topmost", True)
    window.lift.assert_called_once()
    assert tk_root.after.call_count == 2

    # Second tick: window gone, so stop -- no further lift, no re-arm.
    _, second_tick = tk_root.after.call_args[0]
    second_tick()
    window.lift.assert_called_once()
    assert tk_root.after.call_count == 2


def test_click_on_our_window_is_detected_with_a_physical_hit_test(mocker):
    # A click on the calibration prompt must not be mistaken for an AVImark box.
    # Detection hit-tests in physical pixels (WindowFromPoint) so it stays correct
    # under Windows display scaling, where Tk's logical geometry wouldn't line up.
    from vet_soap_notetaker import main

    window = MagicMock()
    window.winfo_id.return_value = 222
    roots = {111: 999, 222: 999, 333: 888}  # 111 and our window 222 share root 999
    mocker.patch.object(
        main.win32gui,
        "WindowFromPoint",
        create=True,
        side_effect=lambda pt: {(10, 10): 111, (500, 500): 333}[pt],
    )
    mocker.patch.object(
        main.win32gui, "GetAncestor", create=True, side_effect=lambda hwnd, _flag: roots[hwnd]
    )

    # Click shares our window's top-level root -> it's on our window -> ignored.
    assert main._click_is_on_window(window, 10, 10) is True
    # Click resolves to a different root (AVImark) -> it's a real box click.
    assert main._click_is_on_window(window, 500, 500) is False


def test_click_is_on_window_falls_back_to_geometry_without_win32():
    # Where Win32 isn't available, fall back to a bounds check so the logic is
    # still exercised (and importable) off-Windows.
    from vet_soap_notetaker import main

    window = MagicMock()
    window.winfo_rootx.return_value = 100
    window.winfo_rooty.return_value = 100
    window.winfo_width.return_value = 50
    window.winfo_height.return_value = 40

    assert main._click_is_on_window(window, 120, 120) is True   # inside bounds
    assert main._click_is_on_window(window, 500, 500) is False  # outside


def test_build_app_wires_pipeline_dependencies_from_config():
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
        api_key="secret-token",
        target_window_matcher="PracticeSoft",
    )
    tk_root = MagicMock()

    tray_app, hotkey_listener, returned_root = build_app(config=config, tk_root=tk_root)

    pipeline = tray_app.pipeline
    assert isinstance(pipeline.recorder, AudioRecorder)
    assert isinstance(pipeline.api_client, ApiClient)
    assert pipeline.api_client.endpoint == "https://example.test/soap"
    assert pipeline.api_client.timeout_seconds == 15
    assert pipeline.api_client.api_key == "secret-token"
    assert isinstance(pipeline.injector, AvimarkInjector)
    assert pipeline.injector.title_marker == "PracticeSoft"
    assert returned_root is tk_root
    tk_root.withdraw.assert_called_once()


def test_tray_icon_turns_yellow_while_backend_call_is_in_flight():
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    pipeline = tray_app.pipeline
    pipeline.recorder = MagicMock(save_wav=lambda path: path.write_bytes(b"wav"))
    pipeline.injector = MagicMock(inject=MagicMock(return_value=True))

    observed_color_mid_call = {}

    def fake_generate_soap_note(_audio_bytes, audio_duration_ms=None):
        icon = tray_app.icon.icon
        observed_color_mid_call["value"] = icon.getpixel(
            (int(icon.width * STATUS_SAMPLE[0]), int(icon.height * STATUS_SAMPLE[1]))
        )
        raise AssertionError("stop before real network/injection work")

    pipeline.api_client = MagicMock(generate_soap_note=fake_generate_soap_note)
    pipeline.state = PipelineState.RECORDING

    try:
        pipeline.toggle_recording()
    except AssertionError:
        pass

    # The processing state shows as a yellow status disc on the dog logo.
    r, g, b = observed_color_mid_call["value"][:3]
    assert r > 200 and g > 200 and b < 60


def test_build_app_wires_hotkey_listener_to_tray_app_trigger():
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, hotkey_listener, _ = build_app(config=config, tk_root=tk_root)
    triggered = threading.Event()
    tray_app.on_hotkey_triggered = triggered.set

    hotkey_listener.on_trigger()

    assert triggered.wait(timeout=1)
    assert tray_app.hotkey_listener is hotkey_listener


def test_build_app_hotkey_trigger_returns_immediately_even_when_pipeline_is_slow():
    # Regression test: the hotkey listener's on_trigger callback fires on the
    # OS-level global keyboard hook thread. If it blocks for as long as the
    # pipeline takes (a real backend call), Windows stalls keyboard delivery
    # system-wide and replays queued keypresses once it returns -- which can
    # re-fire the hotkey without the user actively holding it down. The
    # callback build_app wires up must therefore return near-instantly.
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, hotkey_listener, _ = build_app(config=config, tk_root=tk_root)
    started = threading.Event()
    release_worker = threading.Event()

    def slow_on_hotkey_triggered():
        started.set()
        release_worker.wait(timeout=1)

    tray_app.on_hotkey_triggered = slow_on_hotkey_triggered

    start = time.monotonic()
    hotkey_listener.on_trigger()
    elapsed = time.monotonic() - start

    assert started.wait(timeout=1)
    assert elapsed < 0.1
    release_worker.set()


def test_build_app_wires_configured_hotkey_into_hotkey_listener():
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<alt>+v",
    )
    tk_root = MagicMock()

    _tray_app, hotkey_listener, _ = build_app(config=config, tk_root=tk_root)

    assert hotkey_listener.hotkey == "<ctrl>+<alt>+v"


def test_build_app_flyout_callback_creates_flyout_window_on_injection_failure(mocker):
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    pipeline = tray_app.pipeline

    pipeline.on_flyout_needed("SUBJECTIVE: text")

    mock_flyout_cls.assert_called_once()
    _, kwargs = mock_flyout_cls.call_args
    assert kwargs["master"] is tk_root
    assert kwargs["soap_text"] == "SUBJECTIVE: text"
    # A real note keeps its Copy & Inject / Copy actions.
    assert not kwargs.get("message_only", False)


def test_build_app_error_callback_shows_flyout_with_error_message(mocker):
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    pipeline = tray_app.pipeline

    pipeline.on_error("SOAP Generation Failed: backend unreachable.")

    mock_flyout_cls.assert_called_once()
    _, kwargs = mock_flyout_cls.call_args
    assert kwargs["master"] is tk_root
    assert kwargs["soap_text"] == "SOAP Generation Failed: backend unreachable."
    # An error message is not a note: no Copy & Inject, so it can never be
    # pasted into a patient's chart.
    assert kwargs["message_only"] is True


def test_note_flyout_offers_open_history_that_opens_the_history_window(mocker):
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    mock_history_cls = mocker.patch("vet_soap_notetaker.main.HistoryWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    tray_app.pipeline.on_flyout_needed("SUBJECTIVE: text")

    _, kwargs = mock_flyout_cls.call_args
    open_history = kwargs["on_open_history"]
    assert open_history is not None
    # Clicking it brings the vet to the full history window.
    open_history()
    mock_history_cls.assert_called_once()


def test_error_flyout_has_no_open_history_button(mocker):
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    tray_app.pipeline.on_error("SOAP Generation Failed: backend unreachable.")

    _, kwargs = mock_flyout_cls.call_args
    assert kwargs.get("on_open_history") is None
    assert kwargs["message_only"] is True


def test_error_message_does_not_start_tracking_avimark_windows(mocker):
    # Window tracking only exists so a later Copy & Inject lands in the right
    # chart; an error message has nothing to inject.
    mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()
    injector = MagicMock()
    mocker.patch("vet_soap_notetaker.main.AvimarkInjector", return_value=injector)
    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    tk_root.after.reset_mock()

    tray_app.pipeline.on_error(ui_strings.NOTE_PENDING_MESSAGE)

    injector.remember_active_window.assert_not_called()
    tk_root.after.assert_not_called()


def test_open_last_note_shows_flyout_with_last_soap_text(mocker):
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    tray_app.pipeline.last_soap_text = "SUBJECTIVE: last note"

    tray_app.open_last_note()

    mock_flyout_cls.assert_called_once()
    _, kwargs = mock_flyout_cls.call_args
    assert kwargs["master"] is tk_root
    assert kwargs["soap_text"] == "SUBJECTIVE: last note"


def test_open_settings_opens_settings_window_with_current_config(mocker):
    mock_settings_cls = mocker.patch("vet_soap_notetaker.main.SettingsWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    tray_app.open_settings()

    mock_settings_cls.assert_called_once()
    _, kwargs = mock_settings_cls.call_args
    assert kwargs["master"] is tk_root
    assert kwargs["config"] is config


def test_open_settings_from_tray_thread_is_marshalled_onto_main_thread(mocker):
    # The tray menu fires on the pystray icon thread. Constructing the Tk
    # SettingsWindow directly from a background thread deadlocks (no traceback);
    # it must be marshalled via tk_root.after, exactly like history/note.
    mock_settings_cls = mocker.patch("vet_soap_notetaker.main.SettingsWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)

    def click_from_tray_thread():
        tray_app.open_settings()

    t = threading.Thread(target=click_from_tray_thread)
    t.start()
    t.join()

    # Off the main thread, the window must NOT be built inline; the work is
    # handed to the Tk event loop instead.
    mock_settings_cls.assert_not_called()
    tk_root.after.assert_called_once()
    assert tk_root.after.call_args.args[0] == 0


def test_saving_settings_persists_config_and_updates_live_components(mocker, tmp_path):
    mock_settings_cls = mocker.patch("vet_soap_notetaker.main.SettingsWindow")
    mocker.patch("vet_soap_notetaker.main.autostart", AUTOSTART_FLAG="--autostart")
    mocker.patch("vet_soap_notetaker.hotkey_listener.keyboard.Listener")
    config_path = tmp_path / "config.json"
    mocker.patch("vet_soap_notetaker.main.CONFIG_PATH", config_path)
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
        api_key="old-key",
        target_window_matcher="AVImark",
    )
    tk_root = MagicMock()

    tray_app, hotkey_listener, _ = build_app(config=config, tk_root=tk_root)
    hotkey_listener.start()
    tray_app.open_settings()

    _, kwargs = mock_settings_cls.call_args
    apply_settings = kwargs["on_save"]

    new_config = Config(
        api_endpoint="https://new.example.test/soap",
        api_timeout_seconds=45,
        hotkey="<ctrl>+<alt>+v",
        api_key="new-key",
        target_window_matcher="PracticeSoft",
    )
    apply_settings(new_config)

    pipeline = tray_app.pipeline
    assert pipeline.api_client.endpoint == "https://new.example.test/soap"
    assert pipeline.api_client.timeout_seconds == 45
    assert pipeline.api_client.api_key == "new-key"
    assert pipeline.injector.title_marker == "PracticeSoft"
    assert hotkey_listener.hotkey == "<ctrl>+<alt>+v"

    reloaded = Config.load(config_path)
    assert reloaded.api_endpoint == "https://new.example.test/soap"
    assert reloaded.hotkey == "<ctrl>+<alt>+v"


def test_saving_settings_enables_autostart_when_launch_on_startup_checked(mocker, tmp_path):
    mock_settings_cls = mocker.patch("vet_soap_notetaker.main.SettingsWindow")
    mock_enable = mocker.patch("vet_soap_notetaker.main.autostart.enable")
    mock_disable = mocker.patch("vet_soap_notetaker.main.autostart.disable")
    mocker.patch("vet_soap_notetaker.hotkey_listener.keyboard.Listener")
    mocker.patch("vet_soap_notetaker.main.CONFIG_PATH", tmp_path / "config.json")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, hotkey_listener, _ = build_app(config=config, tk_root=tk_root)
    hotkey_listener.start()
    tray_app.open_settings()
    apply_settings = mock_settings_cls.call_args.kwargs["on_save"]

    apply_settings(replace(config, launch_on_startup=True))
    mock_enable.assert_called_once()
    mock_disable.assert_not_called()

    apply_settings(replace(config, launch_on_startup=False))
    mock_disable.assert_called_once()


def test_build_app_wires_offline_queue_into_pipeline_and_tray_app():
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)

    assert tray_app.offline_queue is tray_app.pipeline.offline_queue
    assert tray_app.offline_queue.api_client is tray_app.pipeline.api_client


def test_view_history_opens_window_on_the_shared_backend_appointments(mocker, tmp_path):
    # The history the vet browses is the backend's appointments -- the same
    # records the mobile app reads -- so every recording shows up, whether it was
    # made on this desktop or on a phone, with all of its animals.
    mock_history_window = mocker.patch("vet_soap_notetaker.main.HistoryWindow")
    mocker.patch(
        "vet_soap_notetaker.backend_history_store.get_cache_path",
        return_value=tmp_path / "appointments_cache.json",
    )
    appointment = Appointment(
        id="appt-1",
        created_at="2026-11-23T09:00:00",
        transcript="tx",
        status="complete",
        exams=[Exam("e1", "2026-11-23T09:00:00", "s", "o", "a", "p", "tx", "Bella", "appt-1")],
    )
    mocker.patch.object(ApiClient, "list_appointments", return_value=[appointment])
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=_config(), tk_root=tk_root)
    tray_app.show_history()

    kwargs = mock_history_window.call_args.kwargs
    assert kwargs["master"] is tk_root
    assert kwargs["load_appointments"]() == [appointment]

    # Save, delete, retry and generate go through the backend so they sync.
    drafts = [ExamDraft("e1", "Belle", "s", "o", "a", "p")]
    save = mocker.patch.object(ApiClient, "save_appointment", return_value=appointment)
    assert kwargs["on_save"]("appt-1", "edited", drafts) == appointment
    save.assert_called_once_with("appt-1", transcript="edited", exams=drafts)

    delete = mocker.patch.object(ApiClient, "delete_appointment")
    assert kwargs["on_delete"]("appt-1") is True
    delete.assert_called_once_with("appt-1")

    retry = mocker.patch.object(ApiClient, "retry_appointment", return_value=appointment)
    assert kwargs["on_retry"]("appt-1") == appointment
    retry.assert_called_once_with("appt-1")

    generate = mocker.patch.object(
        ApiClient, "complete_appointment_notes", return_value=appointment
    )
    assert kwargs["on_complete_notes"]("appt-1") == appointment
    generate.assert_called_once_with("appt-1")


def test_build_app_wires_injection_poller_to_api_client_and_tray_app():
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)

    assert tray_app.injection_poller is not None
    assert tray_app.injection_poller.api_client is tray_app.pipeline.api_client


def _injection_request():
    return {
        "id": "req-1",
        "exam_id": "exam-1",
        "exam": {
            "subjective": "s",
            "objective": "o",
            "assessment": "a",
            "plan": "p",
            "transcript": "t",
        },
    }


_EXPECTED_NOTE = "SUBJECTIVE: s\nOBJECTIVE: o\nASSESSMENT: a\nPLAN: p"


def test_remote_injection_pastes_into_avimark_and_skips_flyout_when_targetable(mocker):
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    inject = mocker.patch.object(
        tray_app.pipeline.injector, "focus_and_inject", return_value=True
    )

    tray_app.injection_poller.on_injection(_injection_request())

    # The note is pasted straight into the AVImark chart; no flyout needed.
    inject.assert_called_once_with(_EXPECTED_NOTE)
    mock_flyout_cls.assert_not_called()


def test_remote_injection_falls_back_to_safety_flyout_when_not_targetable(mocker):
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    mocker.patch.object(
        tray_app.pipeline.injector, "focus_and_inject", return_value=False
    )

    tray_app.injection_poller.on_injection(_injection_request())

    # AVImark wasn't safely targetable, so the note surfaces in the Safety Flyout
    # with the same text, ready for a manual Copy & Inject.
    mock_flyout_cls.assert_called_once()
    _, kwargs = mock_flyout_cls.call_args
    assert kwargs["master"] is tk_root
    assert kwargs["soap_text"] == _EXPECTED_NOTE


def test_a_refused_remote_inject_titles_the_flyout_with_the_pet_name(mocker):
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    tray_app, _, _ = build_app(config=_config(), tk_root=MagicMock())
    mocker.patch.object(tray_app.pipeline.injector, "focus_and_inject", return_value=False)
    request = _injection_request()
    request["exam"]["patient_name"] = "Bella"

    tray_app.injection_poller.on_injection(request)

    kwargs = mock_flyout_cls.call_args.kwargs
    assert kwargs["patient_name"] == "Bella"
    # The name labels the window; it's never part of what gets pasted.
    assert "Bella" not in kwargs["soap_text"]


def test_a_refused_history_inject_titles_the_flyout_with_the_pet_name(mocker):
    mock_history_window = mocker.patch("vet_soap_notetaker.main.HistoryWindow")
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    tray_app, _, _ = build_app(config=_config(), tk_root=MagicMock())
    mocker.patch.object(tray_app.pipeline.injector, "focus_and_inject", return_value=False)
    tray_app.show_history()
    exam = Exam("e1", "2026-11-23", "s", "o", "a", "p", patient_name="Max")

    mock_history_window.call_args.kwargs["on_copy_and_inject"](exam)

    assert mock_flyout_cls.call_args.kwargs["patient_name"] == "Max"


def test_build_app_offline_queue_on_note_ready_shows_flyout(mocker):
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    tray_app.offline_queue.on_note_ready(
        SoapNote("recovered note", "o", "a", "p", patient_name="Bella"), 1
    )

    mock_flyout_cls.assert_called_once()
    _, kwargs = mock_flyout_cls.call_args
    assert kwargs["master"] is tk_root
    assert kwargs["soap_text"].startswith("SUBJECTIVE: recovered note")
    assert "Bella" not in kwargs["soap_text"]
    assert kwargs["patient_name"] == "Bella"


def _calibration_dict():
    sections = ("subjective", "objective", "assessment", "plan")
    return {
        s: {"control_id": 1000 + i, "class_name": "Edit", "rel_x": 0.1, "rel_y": 0.1 * i}
        for i, s in enumerate(sections)
    }


def test_remote_injection_uses_calibrated_per_box_paste_when_calibrated(mocker):
    from vet_soap_notetaker.avimark_calibration import BoxCalibration

    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
        avimark_calibration=_calibration_dict(),
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    calibrated = mocker.patch.object(
        tray_app.pipeline.injector, "focus_and_inject_fields_calibrated", return_value=True
    )
    plain = mocker.patch.object(tray_app.pipeline.injector, "focus_and_inject")

    tray_app.injection_poller.on_injection(_injection_request())

    plain.assert_not_called()
    calibrated.assert_called_once()
    args = calibrated.call_args.args
    assert args[0] == [
        ("subjective", "s"),
        ("objective", "o"),
        ("assessment", "a"),
        ("plan", "p"),
    ]
    assert isinstance(args[1], BoxCalibration)
    assert args[2] == _EXPECTED_NOTE  # single-block fallback text
    mock_flyout_cls.assert_not_called()


def test_remote_injection_calibrated_failure_falls_back_to_flyout(mocker):
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
        avimark_calibration=_calibration_dict(),
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    mocker.patch.object(
        tray_app.pipeline.injector,
        "focus_and_inject_fields_calibrated",
        return_value=False,
    )

    tray_app.injection_poller.on_injection(_injection_request())

    mock_flyout_cls.assert_called_once()
    _, kwargs = mock_flyout_cls.call_args
    assert kwargs["soap_text"] == _EXPECTED_NOTE


def test_inject_note_uses_calibrated_per_box_paste_when_calibration_present(mocker):
    from vet_soap_notetaker.api_client import SoapNote
    from vet_soap_notetaker.main import inject_note

    injector = MagicMock()
    injector.focus_and_inject_fields_calibrated.return_value = True
    calibration = object()  # opaque sentinel -- inject_note just passes it through
    note = SoapNote(subjective="s", objective="o", assessment="a", plan="p")
    fallback = MagicMock()

    result = inject_note(injector, calibration, note, on_fallback=fallback)

    assert result is True
    injector.focus_and_inject.assert_not_called()
    args = injector.focus_and_inject_fields_calibrated.call_args.args
    assert args[0] == [("subjective", "s"), ("objective", "o"), ("assessment", "a"), ("plan", "p")]
    assert args[1] is calibration
    assert args[2] == _EXPECTED_NOTE  # single-block fallback text
    fallback.assert_not_called()


def test_inject_note_uses_single_block_paste_when_not_calibrated(mocker):
    from vet_soap_notetaker.api_client import SoapNote
    from vet_soap_notetaker.main import inject_note

    injector = MagicMock()
    injector.focus_and_inject.return_value = True
    note = SoapNote(subjective="s", objective="o", assessment="a", plan="p")

    result = inject_note(injector, None, note)

    assert result is True
    injector.focus_and_inject.assert_called_once_with(_EXPECTED_NOTE)
    injector.focus_and_inject_fields_calibrated.assert_not_called()


def test_inject_note_offers_fallback_when_injection_is_refused(mocker):
    from vet_soap_notetaker.api_client import SoapNote
    from vet_soap_notetaker.main import inject_note

    injector = MagicMock()
    injector.focus_and_inject.return_value = False  # no targetable AVImark chart
    note = SoapNote(subjective="s", objective="o", assessment="a", plan="p")
    fallback = MagicMock()

    result = inject_note(injector, None, note, on_fallback=fallback)

    assert result is False
    fallback.assert_called_once_with(_EXPECTED_NOTE)


def test_history_inject_callback_persists_then_injects_per_box(mocker, tmp_path):
    # The History window's inject must save the vet's edit and place it per-box,
    # the same path as the mobile Inject -- so edits sync and land in the right
    # AVImark boxes without a separate Save click.
    mocker.patch("vet_soap_notetaker.main.HistoryWindow")
    mocker.patch(
        "vet_soap_notetaker.backend_history_store.get_cache_path",
        return_value=tmp_path / "appointments_cache.json",
    )
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
        avimark_calibration=_calibration_dict(),
    )
    tk_root = MagicMock()

    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    calibrated = mocker.patch.object(
        tray_app.pipeline.injector, "focus_and_inject_fields_calibrated", return_value=True
    )

    tray_app.show_history()
    from vet_soap_notetaker.main import HistoryWindow as _HW  # the patched mock

    kwargs = _HW.call_args.kwargs
    on_inject = kwargs["on_copy_and_inject"]

    # The window hands the (already-persisted) current note to this callback.
    note = Exam(
        id="e1",
        created_at="2026-09-22T00:00:01Z",
        subjective="s",
        objective="o",
        assessment="a",
        plan="p",
        transcript="t",
    )
    on_inject(note)

    calibrated.assert_called_once()
    args = calibrated.call_args.args
    assert args[0] == [("subjective", "s"), ("objective", "o"), ("assessment", "a"), ("plan", "p")]


def _started_app(mocker):
    mocker.patch("vet_soap_notetaker.main.autostart")
    watcher = mocker.patch("vet_soap_notetaker.main.ActivationWatcher").return_value
    tray_app = MagicMock()
    tk_root = MagicMock()
    build = mocker.patch(
        "vet_soap_notetaker.main.build_app", return_value=(tray_app, MagicMock(), tk_root)
    )
    return tray_app, tk_root, watcher, build


def _run_scheduled(tk_root):
    for call in tk_root.after.call_args_list:
        call.args[1]()


def test_start_builds_the_app_on_the_launchers_tk_root(mocker):
    _tray_app, tk_root, _watcher, build = _started_app(mocker)

    from vet_soap_notetaker.main import start

    start(tk_root, autostarted=True, splash=None, instance_lock=MagicMock())

    assert build.call_args.kwargs["tk_root"] is tk_root
    tk_root.mainloop.assert_called_once()


def test_a_manual_launch_opens_history_behind_the_launchers_splash(mocker):
    tray_app, tk_root, watcher, _build = _started_app(mocker)
    splash = MagicMock(cancelled=False)

    from vet_soap_notetaker.main import start

    start(tk_root, autostarted=False, splash=splash, instance_lock=MagicMock())
    _run_scheduled(tk_root)

    # Closing this splash means "never mind": the launch started the app, so it quits.
    tray_app.open_history.assert_called_once_with(
        opened_from="launch", loading=splash, quit_on_cancel=True
    )
    watcher.clear.assert_called_once()
    watcher.watch.assert_called_once_with(tk_root)


def test_an_autostart_launch_stays_quiet_in_the_tray(mocker):
    tray_app, tk_root, watcher, _build = _started_app(mocker)

    from vet_soap_notetaker.main import start

    start(tk_root, autostarted=True, splash=None, instance_lock=MagicMock())
    _run_scheduled(tk_root)

    tray_app.open_history.assert_not_called()
    watcher.watch.assert_called_once_with(tk_root)


def test_the_splash_closes_if_startup_fails(mocker):
    _tray_app, tk_root, _watcher, build = _started_app(mocker)
    build.side_effect = RuntimeError("boom")
    splash = MagicMock()

    from vet_soap_notetaker.main import start

    try:
        start(tk_root, autostarted=False, splash=splash, instance_lock=MagicMock())
    except RuntimeError:
        pass
    else:
        raise AssertionError("startup error was swallowed")

    splash.close.assert_called_once()


def test_a_splash_closed_during_startup_starts_nothing(mocker):
    tray_app, tk_root, watcher, _build = _started_app(mocker)
    splash = MagicMock(cancelled=False)
    splash.update.side_effect = lambda: setattr(splash, "cancelled", True)

    from vet_soap_notetaker.main import start

    start(tk_root, autostarted=False, splash=splash, instance_lock=MagicMock())

    tray_app.backend_supervisor.start.assert_not_called()
    tray_app.icon.run_detached.assert_not_called()
    tray_app.open_history.assert_not_called()
    tk_root.mainloop.assert_not_called()


def test_a_second_launch_request_opens_history_in_the_running_instance(mocker):
    tray_app, tk_root, _watcher, _build = _started_app(mocker)
    watcher_cls = mocker.patch("vet_soap_notetaker.main.ActivationWatcher")

    from vet_soap_notetaker.main import start

    start(tk_root, autostarted=True, splash=None, instance_lock=MagicMock())
    watcher_cls.call_args.kwargs["on_activate"]()

    tray_app.open_history.assert_called_once_with(opened_from="second_launch")


def test_run_hands_off_to_the_launcher(mocker):
    launcher_run = mocker.patch("vet_soap_notetaker.launcher.run")

    from vet_soap_notetaker.main import run

    run(argv=["--autostart"])

    launcher_run.assert_called_once_with(argv=["--autostart"])


def _history_app(mocker):
    history_cls = mocker.patch("vet_soap_notetaker.main.HistoryWindow")
    mocker.patch("vet_soap_notetaker.main.follow_active_avimark")
    loading_cls = mocker.patch("vet_soap_notetaker.main.LoadingWindow")
    loading_cls.return_value.cancelled = False
    tray_app, _, _ = build_app(
        config=Config(api_endpoint="https://example.test/soap", api_timeout_seconds=15,
                      hotkey="<ctrl>+<shift>+r"),
        tk_root=MagicMock(),
    )
    return tray_app, history_cls, loading_cls


def test_a_fresh_history_open_shows_the_splash_until_the_window_is_built(mocker):
    tray_app, history_cls, loading_cls = _history_app(mocker)
    splash = loading_cls.return_value
    order = MagicMock()
    order.attach_mock(splash.show, "splash_show")
    order.attach_mock(history_cls, "history")
    order.attach_mock(splash.close, "splash_close")

    tray_app.open_history(opened_from="tray")

    assert [c[0] for c in order.mock_calls] == ["splash_show", "history", "splash_close"]


def test_the_launch_open_reuses_the_launchers_splash(mocker):
    tray_app, history_cls, loading_cls = _history_app(mocker)
    splash = MagicMock(cancelled=False)

    tray_app.open_history(opened_from="launch", loading=splash)

    loading_cls.assert_not_called()
    history_cls.assert_called_once()
    splash.close.assert_called_once()


def test_the_splash_closes_even_if_history_fails_to_open(mocker):
    tray_app, history_cls, loading_cls = _history_app(mocker)
    history_cls.side_effect = RuntimeError("boom")

    try:
        tray_app.open_history(opened_from="tray")
    except RuntimeError:
        pass

    loading_cls.return_value.close.assert_called_once()


def test_history_is_built_from_the_appointments_fetched_behind_the_splash(mocker):
    tray_app, history_cls, _loading_cls = _history_app(mocker)
    appointments = [MagicMock()]
    mocker.patch(
        "vet_soap_notetaker.main.BackendHistoryStore.list_appointments",
        return_value=appointments,
    )

    tray_app.open_history(opened_from="tray")

    assert history_cls.call_args.kwargs["initial_appointments"] == appointments


def test_history_can_open_on_a_given_appointment_and_animal(mocker):
    tray_app, history_cls, _loading_cls = _history_app(mocker)

    tray_app.open_history(opened_from="flyout", appointment_id="appt-1", exam_id="e2")

    assert history_cls.call_args.kwargs["select"] == ("appt-1", "e2")


def test_opening_an_appointment_in_an_open_history_window_switches_to_it(mocker):
    tray_app, history_cls, _loading_cls = _history_app(mocker)
    tray_app.open_history(opened_from="tray")
    window = history_cls.return_value
    window.winfo_exists.return_value = True

    tray_app.open_history(opened_from="flyout", appointment_id="appt-1", exam_id="e2")

    history_cls.assert_called_once()
    window.select_appointment.assert_called_once_with("appt-1", "e2")
    window.lift.assert_called()


def test_a_queued_recording_with_several_animals_opens_history_on_it(mocker):
    flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    tray_app, history_cls, _loading_cls = _history_app(mocker)
    note = SoapNote("s", "o", "a", "p", exam_id="e1", patient_name="Bella", appointment_id="appt-1")

    tray_app.offline_queue.on_note_ready(note, 2)

    flyout_cls.assert_not_called()
    assert history_cls.call_args.kwargs["select"] == ("appt-1", "e1")


def test_a_hotkey_recording_with_several_animals_opens_history_on_it(mocker):
    tray_app, history_cls, _loading_cls = _history_app(mocker)

    tray_app.pipeline.on_appointment_ready("appt-1", "e1")

    assert history_cls.call_args.kwargs["select"] == ("appt-1", "e1")


def test_a_refused_hotkey_paste_titles_the_flyout_with_the_pet_name(mocker):
    flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    tray_app, _history_cls, _loading_cls = _history_app(mocker)

    tray_app.pipeline.on_flyout_needed("SUBJECTIVE: s", "Bella")

    assert flyout_cls.call_args.kwargs["patient_name"] == "Bella"


def test_the_tray_last_note_opens_history_after_a_several_animal_recording(mocker):
    flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    tray_app, history_cls, _loading_cls = _history_app(mocker)
    pipeline = tray_app.pipeline
    pipeline.last_soap_text = "SUBJECTIVE: s"
    pipeline.last_appointment_id = "appt-1"
    pipeline.last_animal_count = 2

    tray_app.open_last_note()

    flyout_cls.assert_not_called()
    assert history_cls.call_args.kwargs["select"] == ("appt-1", None)


def test_multi_animal_opens_are_reported_by_where_they_came_from(mocker):
    mocker.patch("vet_soap_notetaker.main.HistoryWindow")
    mocker.patch("vet_soap_notetaker.main.follow_active_avimark")
    loading_cls = mocker.patch("vet_soap_notetaker.main.LoadingWindow")
    loading_cls.return_value.cancelled = False
    tray_app, tracker = _tracked_app(mocker)
    note = SoapNote("s", "o", "a", "p", exam_id="e1", appointment_id="appt-1")

    tray_app.pipeline.on_appointment_ready("appt-1", "e1")
    tray_app.offline_queue.on_note_ready(note, 2)

    assert [e["properties"]["opened_from"] for e in tracker.named("history_opened")] == [
        "hotkey", "offline_note",
    ]


def _cancelling_load(mocker, splash):
    # The vet clicks the splash's X while the history fetch is still running.
    def load_in_background(tk_root, load, on_loaded, on_failed):
        splash.cancelled = True
        splash.on_cancel()
        on_loaded(load())

    mocker.patch("vet_soap_notetaker.main._load_in_background", side_effect=load_in_background)


def test_closing_the_splash_of_a_running_app_skips_history_but_keeps_running(mocker):
    tray_app, history_cls, loading_cls = _history_app(mocker)
    _cancelling_load(mocker, loading_cls.return_value)
    quit_ = mocker.patch.object(tray_app, "quit")

    tray_app.open_history(opened_from="tray")

    history_cls.assert_not_called()
    quit_.assert_not_called()


def test_closing_the_launch_splash_quits_the_app_it_started(mocker):
    tray_app, history_cls, _loading_cls = _history_app(mocker)
    splash = MagicMock(cancelled=False)
    _cancelling_load(mocker, splash)
    quit_ = mocker.patch.object(tray_app, "quit")

    tray_app.open_history(opened_from="launch", loading=splash, quit_on_cancel=True)

    history_cls.assert_not_called()
    quit_.assert_called_once()


def test_history_can_open_again_after_a_cancelled_open(mocker):
    tray_app, history_cls, loading_cls = _history_app(mocker)
    _cancelling_load(mocker, loading_cls.return_value)
    tray_app.open_history(opened_from="tray")
    loading_cls.return_value.cancelled = False
    mocker.patch(
        "vet_soap_notetaker.main._load_in_background",
        side_effect=lambda tk_root, load, on_loaded, on_failed: on_loaded(load()),
    )

    tray_app.open_history(opened_from="tray")

    history_cls.assert_called_once()


def test_the_splash_closes_if_the_history_fetch_fails(mocker):
    tray_app, history_cls, loading_cls = _history_app(mocker)
    mocker.patch(
        "vet_soap_notetaker.main._load_in_background",
        side_effect=lambda tk_root, load, on_loaded, on_failed: on_failed(RuntimeError("boom")),
    )

    tray_app.open_history(opened_from="tray")

    history_cls.assert_not_called()
    loading_cls.return_value.close.assert_called()


def test_reopening_an_open_history_window_shows_no_splash(mocker):
    tray_app, history_cls, loading_cls = _history_app(mocker)
    history_cls.return_value.winfo_exists.return_value = True
    tray_app.open_history(opened_from="tray")
    loading_cls.reset_mock()

    tray_app.open_history(opened_from="launch")

    loading_cls.assert_not_called()
    history_cls.assert_called_once()


def test_an_open_requested_while_history_is_loading_does_not_stack_another(mocker):
    # The splash's update() can run queued Tk callbacks -- e.g. a second-launch
    # request or a tray click -- while the first open is still under way.
    tray_app, history_cls, loading_cls = _history_app(mocker)
    splash = loading_cls.return_value
    splash.show.side_effect = lambda: tray_app.open_history(opened_from="second_launch")

    tray_app.open_history(opened_from="tray")

    loading_cls.assert_called_once()
    history_cls.assert_called_once()
    splash.lift.assert_called()


def test_opening_history_again_raises_the_open_window_instead_of_stacking_another(mocker):
    mock_history_window = mocker.patch("vet_soap_notetaker.main.HistoryWindow")
    mocker.patch("vet_soap_notetaker.main.follow_active_avimark")
    window = mock_history_window.return_value
    window.winfo_exists.return_value = True
    tray_app, _, _ = build_app(
        config=Config(api_endpoint="https://example.test/soap", api_timeout_seconds=15,
                      hotkey="<ctrl>+<shift>+r"),
        tk_root=MagicMock(),
    )

    tray_app.open_history(opened_from="tray")
    tray_app.open_history(opened_from="launch")

    mock_history_window.assert_called_once()
    window.deiconify.assert_called_once()
    window.lift.assert_called_once()

    # Once the vet closes it, the next open builds a fresh window.
    window.winfo_exists.return_value = False
    tray_app.open_history(opened_from="tray")
    assert mock_history_window.call_count == 2


def test_build_app_wires_the_generate_timeout_from_config():
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
        api_generate_timeout_seconds=600,
    )

    tray_app, _, _ = build_app(config=config, tk_root=MagicMock())

    assert tray_app.pipeline.api_client.generate_timeout_seconds == 600
    assert tray_app.pipeline.api_client.timeout_seconds == 15


def test_saving_settings_applies_the_generate_timeout_live(mocker, tmp_path):
    mock_settings_cls = mocker.patch("vet_soap_notetaker.main.SettingsWindow")
    mocker.patch("vet_soap_notetaker.main.autostart", AUTOSTART_FLAG="--autostart")
    mocker.patch("vet_soap_notetaker.main.CONFIG_PATH", tmp_path / "config.json")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tray_app, _, _ = build_app(config=config, tk_root=MagicMock())
    tray_app.open_settings()
    apply_settings = mock_settings_cls.call_args.kwargs["on_save"]

    apply_settings(replace(config, api_generate_timeout_seconds=700))

    assert tray_app.pipeline.api_client.generate_timeout_seconds == 700


def test_hotkey_while_processing_shows_a_message_only_busy_notice(mocker):
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tk_root = MagicMock()
    tray_app, _, _ = build_app(config=config, tk_root=tk_root)
    tray_app.pipeline.state = PipelineState.PROCESSING

    tray_app.on_hotkey_triggered()

    mock_flyout_cls.assert_called_once()
    kwargs = mock_flyout_cls.call_args.kwargs
    assert kwargs["soap_text"] == ui_strings.STILL_PROCESSING_PREVIOUS_NOTE
    assert kwargs["message_only"] is True
    assert tray_app.pipeline.state == PipelineState.PROCESSING


def test_repeated_hotkey_presses_while_processing_show_only_one_busy_notice(mocker):
    # A frustrated vet may press the hotkey several times; don't stack windows.
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    mock_flyout_cls.return_value.winfo_exists.return_value = True
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tray_app, _, _ = build_app(config=config, tk_root=MagicMock())
    tray_app.pipeline.state = PipelineState.PROCESSING

    tray_app.on_hotkey_triggered()
    tray_app.on_hotkey_triggered()
    tray_app.on_hotkey_triggered()

    mock_flyout_cls.assert_called_once()


def test_a_note_the_queue_gave_up_on_is_reported_in_a_message_only_flyout(mocker):
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    tray_app, _, _ = build_app(config=config, tk_root=MagicMock())

    tray_app.offline_queue.on_gave_up("exam-123")

    mock_flyout_cls.assert_called_once()
    kwargs = mock_flyout_cls.call_args.kwargs
    assert kwargs["soap_text"] == ui_strings.NOTE_PENDING_GAVE_UP_MESSAGE
    assert kwargs["message_only"] is True


# --- Analytics: identity + settings ----------------------------------------

from tests.fakes import RecordingAnalytics  # noqa: E402
from vet_soap_notetaker.analytics import DesktopAnalytics  # noqa: E402


def _config(**overrides):
    values = dict(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
    )
    values.update(overrides)
    return Config(**values)


def test_build_app_builds_analytics_from_config_by_default():
    tray_app, _, _ = build_app(config=_config(), tk_root=MagicMock())

    assert isinstance(tray_app.analytics, DesktopAnalytics)
    assert tray_app.analytics.enabled is False  # no key configured


def test_api_requests_carry_the_analytics_identity(mocker):
    tracker = RecordingAnalytics(distinct_id="demo-vet-1")
    tray_app, _, _ = build_app(config=_config(), tk_root=MagicMock(), analytics=tracker)

    headers = tray_app.pipeline.api_client.extra_headers()

    assert headers["X-POSTHOG-DISTINCT-ID"] == "demo-vet-1"
    assert headers["X-VSN-Client"] == "desktop"


def test_saving_settings_reconfigures_analytics_and_reports_which_fields_changed(
    mocker, tmp_path
):
    mock_settings_cls = mocker.patch("vet_soap_notetaker.main.SettingsWindow")
    mocker.patch("vet_soap_notetaker.main.autostart", AUTOSTART_FLAG="--autostart")
    mocker.patch("vet_soap_notetaker.hotkey_listener.keyboard.Listener")
    mocker.patch("vet_soap_notetaker.main.CONFIG_PATH", tmp_path / "config.json")
    tracker = RecordingAnalytics()
    config = _config(api_key="old-secret")
    tray_app, _, _ = build_app(config=config, tk_root=MagicMock(), analytics=tracker)
    tray_app.open_settings()
    apply_settings = mock_settings_cls.call_args.kwargs["on_save"]

    new_config = replace(
        config, api_key="new-secret", analytics_user_id="demo-vet-1", analytics_environment="demo"
    )
    apply_settings(new_config)

    assert tracker.reconfigured == [new_config]
    props = tracker.only("settings_saved")["properties"]
    assert props["fields_changed"] == ["analytics_environment", "analytics_user_id", "api_key"]
    # Names only: never the values (the API key, the user id).
    assert "new-secret" not in repr(tracker.events)
    assert "demo-vet-1" not in repr(tracker.events)


def test_history_regenerate_asks_for_every_animal_in_the_appointment(mocker):
    mock_history_window = mocker.patch("vet_soap_notetaker.main.HistoryWindow")
    notes = [PatientNote("Bella", "s", "o", "a", "p")]
    regenerate = mocker.patch.object(ApiClient, "regenerate_appointment", return_value=notes)
    tray_app, _, _ = build_app(config=_config(), tk_root=MagicMock())
    tray_app.show_history()

    result = mock_history_window.call_args.kwargs["on_regenerate"](
        "corrected", appointment_id="appt-1"
    )

    regenerate.assert_called_once_with("corrected", appointment_id="appt-1")
    assert result == notes


# --- Analytics: injects, flyouts, history ----------------------------------


def _tracked_app(mocker, config=None):
    tracker = RecordingAnalytics()
    tray_app, _, tk_root = build_app(
        config=config or _config(), tk_root=MagicMock(), analytics=tracker
    )
    return tray_app, tracker


def _inject_returns(mocker, tray_app, method, injected, result):
    injector = tray_app.pipeline.injector

    def fake(*args, **kwargs):
        injector.last_result = result
        return injected

    return mocker.patch.object(injector, method, side_effect=fake)


def test_a_remote_inject_reports_the_request_and_how_it_landed(mocker):
    mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    tray_app, tracker = _tracked_app(mocker)
    _inject_returns(mocker, tray_app, "focus_and_inject", True, "single_block")

    tray_app.injection_poller.on_injection(_injection_request())

    assert tracker.only("injection_completed")["properties"] == {
        "source": "remote",
        "exam_id": "exam-1",
        "request_id": "req-1",
        "result": "single_block",
        "calibrated": False,
        "fallback_flyout_shown": False,
        "injected": True,
        "box_classes": None,
        "box_match": None,
        "box_chars_sent": None,
        "box_chars_after": None,
    }


def test_a_refused_remote_inject_reports_the_fallback_flyout(mocker):
    mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    tray_app, tracker = _tracked_app(mocker)
    _inject_returns(mocker, tray_app, "focus_and_inject", False, "refused_ambiguous")

    tray_app.injection_poller.on_injection(_injection_request())

    props = tracker.only("injection_completed")["properties"]
    assert props["result"] == "refused_ambiguous"
    assert props["fallback_flyout_shown"] is True
    assert tracker.only("flyout_shown")["properties"] == {"kind": "note", "reason": "inject_refused"}


def test_a_calibrated_remote_inject_is_reported_as_calibrated(mocker):
    mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    tray_app, tracker = _tracked_app(mocker, _config(avimark_calibration=_calibration_dict()))
    _inject_returns(mocker, tray_app, "focus_and_inject_fields_calibrated", True, "per_box")

    tray_app.injection_poller.on_injection(_injection_request())

    props = tracker.only("injection_completed")["properties"]
    assert props["calibrated"] is True
    assert props["result"] == "per_box"


def test_a_calibrated_inject_reports_how_each_box_was_found_and_filled(mocker):
    mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    tray_app, tracker = _tracked_app(mocker, _config(avimark_calibration=_calibration_dict()))
    injector = tray_app.pipeline.injector
    report = {
        section: {"class": "TDBRichEdit", "match": "id", "chars_sent": 10 + i, "chars_after": i}
        for i, section in enumerate(("subjective", "objective", "assessment", "plan"))
    }

    def fake(*args, **kwargs):
        injector.last_result = "per_box"
        injector.last_box_report = report
        return True

    mocker.patch.object(injector, "focus_and_inject_fields_calibrated", side_effect=fake)

    tray_app.injection_poller.on_injection(_injection_request())

    props = tracker.only("injection_completed")["properties"]
    assert props["box_classes"] == {s: "TDBRichEdit" for s in report}
    assert props["box_match"] == {s: "id" for s in report}
    assert props["box_chars_sent"] == {"subjective": 10, "objective": 11, "assessment": 12, "plan": 13}
    assert props["box_chars_after"] == {"subjective": 0, "objective": 1, "assessment": 2, "plan": 3}


def test_history_open_inject_and_copy_are_reported(mocker, tmp_path):
    mock_history_window = mocker.patch("vet_soap_notetaker.main.HistoryWindow")
    mocker.patch("vet_soap_notetaker.main.clipboard.copy")
    tray_app, tracker = _tracked_app(mocker)
    _inject_returns(mocker, tray_app, "focus_and_inject", True, "single_block")

    tray_app.show_history()
    kwargs = mock_history_window.call_args.kwargs
    exam = Exam(id="e1", created_at="t", subjective="s", objective="o", assessment="a", plan="p")
    kwargs["on_copy_and_inject"](exam)
    kwargs["on_copy_to_clipboard"]("SUBJECTIVE: s")

    assert tracker.only("history_opened")["properties"] == {"opened_from": "tray"}
    props = tracker.only("injection_completed")["properties"]
    assert (props["source"], props["exam_id"]) == ("history", "e1")
    assert tracker.only("note_copied")["properties"] == {"source": "history"}


def test_flyout_buttons_are_reported(mocker):
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    mocker.patch("vet_soap_notetaker.main.HistoryWindow")
    mocker.patch("vet_soap_notetaker.main.clipboard.copy")
    tray_app, tracker = _tracked_app(mocker)
    _inject_returns(mocker, tray_app, "focus_and_inject", True, "single_block")

    for _ in range(3):
        tray_app.offline_queue.on_note_ready(SoapNote("note", "o", "a", "p"), None)
    first, second, third = (c.kwargs for c in mock_flyout_cls.call_args_list)
    first["on_copy_and_inject"]("SUBJECTIVE: note")
    second["on_copy_to_clipboard"]("SUBJECTIVE: note")
    third["on_open_history"]()

    assert [e["properties"] for e in tracker.named("flyout_shown")] == [
        {"kind": "note", "reason": "offline_note"}
    ] * 3
    assert [e["properties"]["action"] for e in tracker.named("flyout_action")] == [
        "copy_inject",
        "copy",
        "open_history",
    ]
    assert tracker.only("injection_completed")["properties"]["source"] == "flyout"
    assert tracker.only("history_opened")["properties"] == {"opened_from": "flyout"}


def test_the_tray_last_note_flyout_is_reported(mocker):
    mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    tray_app, tracker = _tracked_app(mocker)
    tray_app.pipeline.last_soap_text = "SUBJECTIVE: last"

    tray_app.open_last_note()

    assert tracker.only("flyout_shown")["properties"] == {"kind": "note", "reason": "tray_last_note"}


def test_message_flyouts_are_reported_by_kind_only(mocker):
    mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    tray_app, tracker = _tracked_app(mocker)

    tray_app.pipeline.on_error(ui_strings.NOTE_PENDING_MESSAGE)
    tray_app.pipeline.on_error("SOAP Generation Failed: backend returned 502: ZZ_PATIENT_SENTINEL")
    tray_app.offline_queue.on_gave_up("exam-1")
    tray_app.pipeline.state = PipelineState.PROCESSING
    tray_app.on_hotkey_triggered()

    kinds = [e["properties"] for e in tracker.named("flyout_shown")]
    assert kinds == [
        {"kind": "message", "reason": "note_pending"},
        {"kind": "message", "reason": "error"},
        {"kind": "message", "reason": "gave_up"},
        {"kind": "message", "reason": "busy"},
    ]
    assert "ZZ_PATIENT_SENTINEL" not in repr(tracker.events)


# --- Analytics: calibration, lifecycle, privacy -----------------------------

from vet_soap_notetaker.avimark_calibration import BoxCalibration  # noqa: E402


def _start_calibration(mocker, tmp_path, config=None):
    mocker.patch("vet_soap_notetaker.main.CONFIG_PATH", tmp_path / "config.json")
    toplevel = mocker.patch("vet_soap_notetaker.main.tk.Toplevel")
    window = toplevel.return_value
    window.winfo_screenwidth.return_value = 1920
    window.winfo_screenheight.return_value = 1080
    window.winfo_width.return_value = 300
    window.winfo_height.return_value = 120
    mocker.patch("vet_soap_notetaker.main.tk.Label")
    listener_cls = mocker.patch("pynput.mouse.Listener")
    controller_cls = mocker.patch("vet_soap_notetaker.main.CalibrationController")
    tracker = RecordingAnalytics()
    tray_app, _, _ = build_app(config=config or _config(), tk_root=MagicMock(), analytics=tracker)

    tray_app.calibrate()

    callbacks = controller_cls.call_args.kwargs
    on_close = next(
        call.args[1] for call in window.protocol.call_args_list
        if call.args[0] == "WM_DELETE_WINDOW"
    )
    return tracker, callbacks, on_close, window, listener_cls.return_value


def test_a_completed_calibration_reports_restarts_and_prompt_clicks(mocker, tmp_path):
    tracker, callbacks, _, _, _ = _start_calibration(mocker, tmp_path)

    callbacks["prompt"]("objective", 1, 4)
    callbacks["warn"]()
    callbacks["invalid"]()
    callbacks["save"](BoxCalibration.from_dict(_calibration_dict()))
    callbacks["close"]()

    assert tracker.only("calibration_started")["properties"] == {"is_recalibration": False}
    assert tracker.only("calibration_invalid")["properties"] == {"attempt": 1}
    props = tracker.only("calibration_completed")["properties"]
    assert props["invalid_restarts"] == 1
    assert props["prompt_clicks"] == 1
    assert isinstance(props["duration_ms"], int)
    assert props["box_classes"] == {
        "subjective": "Edit", "objective": "Edit", "assessment": "Edit", "plan": "Edit",
    }
    assert tracker.named("calibration_abandoned") == []


def test_closing_the_calibration_window_stops_the_mouse_hook_and_reports_it(mocker, tmp_path):
    tracker, callbacks, on_close, window, listener = _start_calibration(mocker, tmp_path)
    callbacks["prompt"]("subjective", 0, 4)
    callbacks["prompt"]("objective", 1, 4)

    on_close()

    # Before this, closing with X left the global mouse hook running.
    listener.stop.assert_called_once()
    window.destroy.assert_called_once()
    props = tracker.only("calibration_abandoned")["properties"]
    assert props["boxes_captured"] == 1
    assert isinstance(props["duration_ms"], int)


def test_recalibrating_is_reported_as_such(mocker, tmp_path):
    tracker, _, _, _, _ = _start_calibration(
        mocker, tmp_path, _config(avimark_calibration=_calibration_dict())
    )
    assert tracker.only("calibration_started")["properties"] == {"is_recalibration": True}


def test_build_app_reports_app_started_and_attaches_analytics_to_the_tray():
    tracker = RecordingAnalytics()
    tray_app, _, _ = build_app(
        config=_config(avimark_calibration=_calibration_dict()), tk_root=MagicMock(), analytics=tracker
    )

    assert tracker.only("app_started")["properties"] == {
        "calibrated": True,
        "launch_on_startup": False,
    }
    assert tray_app.analytics is tracker


def test_no_desktop_event_ever_carries_patient_data(mocker, tmp_path):
    sentinel = "ZZ_PATIENT_SENTINEL"
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    mock_history_window = mocker.patch("vet_soap_notetaker.main.HistoryWindow")
    mock_settings_cls = mocker.patch("vet_soap_notetaker.main.SettingsWindow")
    mocker.patch("vet_soap_notetaker.main.clipboard.copy")
    mocker.patch("vet_soap_notetaker.main.autostart", AUTOSTART_FLAG="--autostart")
    mocker.patch("vet_soap_notetaker.hotkey_listener.keyboard.Listener")
    mocker.patch("vet_soap_notetaker.main.CONFIG_PATH", tmp_path / "config.json")
    tracker = RecordingAnalytics()
    tray_app, _, _ = build_app(config=_config(), tk_root=MagicMock(), analytics=tracker)
    pipeline = tray_app.pipeline
    _inject_returns(mocker, tray_app, "focus_and_inject", False, "refused_no_window")
    note = SoapNote(sentinel, sentinel, sentinel, sentinel, transcript=sentinel, exam_id="e1")

    # Hotkey: record -> note (refused, flyout) -> then a failing one.
    pipeline.recorder = MagicMock(save_wav=lambda path: path.write_bytes(sentinel.encode()))
    pipeline.api_client = MagicMock(generate_soap_note=MagicMock(return_value=note))
    pipeline.injector.inject = MagicMock(return_value=False)
    pipeline.toggle_recording()
    pipeline.toggle_recording()
    from vet_soap_notetaker.api_client import ApiClientError
    pipeline.api_client.generate_soap_note.side_effect = ApiClientError(f"502: {sentinel}")
    pipeline.recordings_dir = tmp_path / "recordings"
    pipeline.offline_queue = None
    pipeline.toggle_recording()
    pipeline.toggle_recording()
    # Remote inject, offline note, flyout buttons, history, settings.
    request = _injection_request()
    request["exam"] = {f: sentinel for f in ("subjective", "objective", "assessment", "plan", "transcript")}
    tray_app.injection_poller.on_injection(request)
    tray_app.offline_queue.on_note_ready(
        SoapNote(sentinel, sentinel, sentinel, sentinel, patient_name=sentinel), 1
    )
    flyout_kwargs = mock_flyout_cls.call_args.kwargs
    flyout_kwargs["on_copy_and_inject"](sentinel)
    flyout_kwargs["on_copy_to_clipboard"](sentinel)
    tray_app.show_history()
    history = mock_history_window.call_args.kwargs
    history["on_copy_and_inject"](
        Exam(id="e1", created_at="t", subjective=sentinel, objective=sentinel,
             assessment=sentinel, plan=sentinel, patient_name=sentinel)
    )
    history["on_copy_to_clipboard"](sentinel)
    tray_app.open_settings()
    mock_settings_cls.call_args.kwargs["on_save"](
        replace(_config(), api_key=sentinel, analytics_user_id=sentinel)
    )

    assert len(tracker.events) >= 15
    # Forwarded log lines are covered too (the failing generate logs its error).
    assert tracker.named("diagnostic_log")
    assert sentinel not in repr(tracker.events)


def test_diagnostic_log_lines_are_forwarded_to_analytics_once(mocker):
    tracker = RecordingAnalytics()
    build_app(config=_config(), tk_root=MagicMock(), analytics=RecordingAnalytics())
    build_app(config=_config(), tk_root=MagicMock(), analytics=tracker)

    logging.getLogger("vet_soap_notetaker.avimark_injector").warning("box %r unresolved", "plan")
    logging.getLogger("vet_soap_notetaker.history_ui").warning("not a diagnostic logger")

    assert [e["properties"] for e in tracker.named("diagnostic_log")] == [
        {"logger": "avimark_injector", "level": "WARNING", "message": "box 'plan' unresolved"}
    ]


def test_every_injection_completed_has_the_same_properties_whatever_its_source(mocker):
    # One shape for every source, so dashboards can group and filter on any
    # property without special-casing where the inject came from.
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    mock_history_window = mocker.patch("vet_soap_notetaker.main.HistoryWindow")
    tray_app, tracker = _tracked_app(mocker)
    _inject_returns(mocker, tray_app, "focus_and_inject", True, "single_block")
    pipeline = tray_app.pipeline
    pipeline.recorder = MagicMock(save_wav=lambda path: path.write_bytes(b"wav"))
    pipeline.api_client = MagicMock(
        generate_soap_note=MagicMock(return_value=SoapNote("s", "o", "a", "p", exam_id="e1"))
    )
    pipeline.injector.inject = MagicMock(return_value=True)

    pipeline.toggle_recording()
    pipeline.toggle_recording()
    tray_app.injection_poller.on_injection(_injection_request())
    tray_app.show_history()
    mock_history_window.call_args.kwargs["on_copy_and_inject"](
        Exam(id="e1", created_at="t", subjective="s", objective="o", assessment="a", plan="p")
    )
    tray_app.offline_queue.on_note_ready(SoapNote("s", "o", "a", "p"), None)
    mock_flyout_cls.call_args.kwargs["on_copy_and_inject"]("SUBJECTIVE: s")

    events = tracker.named("injection_completed")
    assert sorted(e["properties"]["source"] for e in events) == [
        "flyout", "history", "hotkey", "remote",
    ]
    expected_keys = {
        "source", "exam_id", "request_id", "result", "calibrated",
        "fallback_flyout_shown", "injected",
        "box_classes", "box_match", "box_chars_sent", "box_chars_after",
    }
    for event in events:
        assert set(event["properties"]) == expected_keys, event


# --- the flyout's Copy & Inject places the note per box when calibrated ----------


def _flyout_copy_and_inject(mocker, calibration=None):
    """Build the app, open the "Open Last SOAP Note" flyout, and return its
    Copy & Inject callback plus the injector (its paste methods stubbed)."""
    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
        avimark_calibration=calibration,
    )
    tray_app, _, _ = build_app(config=config, tk_root=MagicMock())
    injector = tray_app.pipeline.injector
    mocker.patch.object(injector, "remember_active_window")
    mocker.patch.object(injector, "track_active_window")
    mocker.patch.object(injector, "focus_and_inject", return_value=True)
    mocker.patch.object(injector, "focus_and_inject_fields_calibrated", return_value=True)
    tray_app.pipeline.last_soap_text = _EXPECTED_NOTE

    tray_app.open_last_note()

    return mock_flyout_cls.call_args.kwargs["on_copy_and_inject"], injector


def test_flyout_copy_and_inject_places_the_note_per_box_when_calibrated(mocker):
    from vet_soap_notetaker.avimark_calibration import BoxCalibration

    copy_and_inject, injector = _flyout_copy_and_inject(mocker, _calibration_dict())

    # The vet edited the Plan in the flyout before clicking.
    copy_and_inject("SUBJECTIVE: s\nOBJECTIVE: o\nASSESSMENT: a\nPLAN: p, edited")

    injector.focus_and_inject.assert_not_called()
    fields, calibration, fallback_text = injector.focus_and_inject_fields_calibrated.call_args.args
    assert fields == [
        ("subjective", "s"),
        ("objective", "o"),
        ("assessment", "a"),
        ("plan", "p, edited"),
    ]
    assert isinstance(calibration, BoxCalibration)
    assert fallback_text == "SUBJECTIVE: s\nOBJECTIVE: o\nASSESSMENT: a\nPLAN: p, edited"


def test_flyout_copy_and_inject_is_one_block_when_the_headers_were_edited_away(mocker):
    copy_and_inject, injector = _flyout_copy_and_inject(mocker, _calibration_dict())

    copy_and_inject("Just the plan, the rest deleted")

    injector.focus_and_inject_fields_calibrated.assert_not_called()
    injector.focus_and_inject.assert_called_once_with("Just the plan, the rest deleted")


def test_flyout_copy_and_inject_is_one_block_when_not_calibrated(mocker):
    copy_and_inject, injector = _flyout_copy_and_inject(mocker, None)

    copy_and_inject(_EXPECTED_NOTE)

    injector.focus_and_inject_fields_calibrated.assert_not_called()
    injector.focus_and_inject.assert_called_once_with(_EXPECTED_NOTE)


def test_flyout_copy_and_inject_reports_a_flyout_inject(mocker):
    from tests.fakes import RecordingAnalytics

    mock_flyout_cls = mocker.patch("vet_soap_notetaker.main.FlyoutWindow")
    tracker = RecordingAnalytics()
    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
        avimark_calibration=_calibration_dict(),
    )
    tray_app, _, _ = build_app(config=config, tk_root=MagicMock(), analytics=tracker)
    injector = tray_app.pipeline.injector
    mocker.patch.object(injector, "remember_active_window")
    mocker.patch.object(injector, "track_active_window")
    mocker.patch.object(injector, "focus_and_inject_fields_calibrated", return_value=True)
    tray_app.pipeline.last_soap_text = _EXPECTED_NOTE
    tray_app.open_last_note()

    mock_flyout_cls.call_args.kwargs["on_copy_and_inject"](_EXPECTED_NOTE)

    injects = [e for e in tracker.events if e["event"] == "injection_completed"]
    assert len(injects) == 1
    assert injects[0]["properties"]["source"] == "flyout"
    assert injects[0]["properties"]["calibrated"] is True
    mock_flyout_cls.return_value.destroy.assert_called_once()


def test_the_hotkey_pipeline_reads_the_live_calibration(mocker):
    from vet_soap_notetaker.avimark_calibration import BoxCalibration

    config = Config(
        api_endpoint="https://example.test/soap",
        api_timeout_seconds=15,
        hotkey="<ctrl>+<shift>+r",
        avimark_calibration=_calibration_dict(),
    )
    tray_app, _, _ = build_app(config=config, tk_root=MagicMock())

    assert isinstance(tray_app.pipeline.get_calibration(), BoxCalibration)


def test_a_partial_per_box_inject_says_which_sections_are_missing(mocker):
    # Some boxes hold their section and some don't. The chart already has most of
    # the note, so what the vet needs is the names of what's missing and the fact
    # that clicking again finishes it (a re-inject is select-all-then-paste, so it
    # rewrites the boxes that landed with the same text).
    from vet_soap_notetaker.api_client import SoapNote
    from vet_soap_notetaker.main import inject_note

    injector = MagicMock()
    injector.focus_and_inject_fields_calibrated.return_value = False
    injector.last_result = "partial_per_box"
    injector.last_missing_sections = ["assessment", "plan"]
    note = SoapNote(subjective="s", objective="o", assessment="a", plan="p")
    fallback = MagicMock()
    message = MagicMock()

    result = inject_note(
        injector, object(), note, on_fallback=fallback, on_message=message
    )

    assert result is False
    said = message.call_args.args[0]
    assert "Assessment" in said and "Plan" in said
    assert ui_strings.BUTTON_COPY_AND_INJECT in said
    # No safety flyout: its whole-note paste would go on top of the boxes that
    # already landed, which is a worse mess than a missing section.
    fallback.assert_not_called()


def test_a_clipboard_held_by_another_program_is_explained(mocker):
    # Otherwise the vet's conclusion is that AVImark or the note is broken, when the
    # actual cause is a third program and the actual fix is unrelated to both.
    from vet_soap_notetaker.api_client import SoapNote
    from vet_soap_notetaker.main import inject_note

    injector = MagicMock()
    injector.focus_and_inject_fields_calibrated.return_value = False
    injector.last_result = "refused_clipboard"
    injector.last_missing_sections = []
    note = SoapNote(subjective="s", objective="o", assessment="a", plan="p")
    fallback = MagicMock()
    message = MagicMock()

    result = inject_note(
        injector, object(), note, on_fallback=fallback, on_message=message
    )

    assert result is False
    assert message.call_args.args[0] == ui_strings.INJECT_CLIPBOARD_BUSY
    # Nothing was written, so the note still goes on screen to read off.
    fallback.assert_called_once_with(_EXPECTED_NOTE)


def test_an_ordinary_refusal_is_not_given_a_clipboard_explanation(mocker):
    from vet_soap_notetaker.api_client import SoapNote
    from vet_soap_notetaker.main import inject_note

    injector = MagicMock()
    injector.focus_and_inject_fields_calibrated.return_value = False
    injector.last_result = "refused_no_window"
    injector.last_missing_sections = []
    note = SoapNote(subjective="s", objective="o", assessment="a", plan="p")
    fallback = MagicMock()
    message = MagicMock()

    inject_note(injector, object(), note, on_fallback=fallback, on_message=message)

    message.assert_not_called()
    fallback.assert_called_once_with(_EXPECTED_NOTE)
