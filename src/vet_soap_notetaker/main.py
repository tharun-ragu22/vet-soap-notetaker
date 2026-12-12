import logging
import sys
import threading
import time
import tkinter as tk
from dataclasses import asdict, replace
from pathlib import Path


from vet_soap_notetaker import autostart, clipboard, dpi, log_forwarding
from vet_soap_notetaker.activation import ACTIVATION_FILE_NAME, ActivationWatcher
from vet_soap_notetaker.analytics import DesktopAnalytics, NullAnalytics, injection_properties
from vet_soap_notetaker.api_client import ApiClient, SoapNote
from vet_soap_notetaker.audio_recorder import AudioRecorder
from vet_soap_notetaker.avimark_calibration import BoxCalibration
from vet_soap_notetaker.avimark_injector import AvimarkInjector
from vet_soap_notetaker.calibration_ui import CalibrationController, prompt_window_position
from vet_soap_notetaker.config import Config
from vet_soap_notetaker.flyout_ui import FlyoutWindow
from vet_soap_notetaker.backend_history_store import BackendHistoryStore
from vet_soap_notetaker.history_ui import HistoryWindow
from vet_soap_notetaker.hotkey_listener import HotkeyListener
from vet_soap_notetaker.backend_supervisor import (
    BackendSupervisor,
    default_backend_launch,
    find_bundled_backend,
)
from vet_soap_notetaker.injection_poller import InjectionPoller
from vet_soap_notetaker.loading_ui import LoadingWindow
from vet_soap_notetaker.logger import LOGGER_NAME
from vet_soap_notetaker.offline_queue import OfflineQueue
from vet_soap_notetaker.paths import get_appdata_base_dir
from vet_soap_notetaker.pipeline import (
    Pipeline,
    format_soap_text,
    parse_soap_text,
    section_fields,
)
from vet_soap_notetaker.settings_ui import SettingsWindow
from vet_soap_notetaker import ui_strings
from vet_soap_notetaker.tray_app import TrayApp
from vet_soap_notetaker.window_icon import apply_window_icon

# Win32 is only present on Windows (stubbed in tests); the app only runs for real
# there. Used to hit-test calibration clicks against our own window in physical
# pixels -- the same coordinate space pynput and WindowFromPoint use.
import win32gui

# GetAncestor(..., GA_ROOT=2) walks a window handle up to its top-level window.
_GA_ROOT = 2

logger = logging.getLogger("vet_soap_notetaker.main")

CONFIG_PATH = Path.home() / ".vetscribe" / "config.json"

# The loggers whose lines are forwarded (scrubbed) to PostHog: how injects,
# calibration, recordings, the offline queue and the bundled backend went.
DIAGNOSTIC_LOGGERS = (
    "avimark_injector",
    "calibration_ui",
    "pipeline",
    "offline_queue",
    "backend_supervisor",
    "api_client",
)


def _load_calibration(config):
    """Rehydrate the saved AVImark box calibration, or None if not calibrated."""
    if not config.avimark_calibration:
        return None
    return BoxCalibration.from_dict(config.avimark_calibration)


def _inject_notice(injector, partial):
    """What to tell the vet about an inject that didn't land, if anything.

    Only the two clipboard outcomes get an explanation: every other refusal (no
    AVImark window, several charts open, not foreground) already shows the note in
    the safety flyout, which is self-explanatory.
    """
    if partial:
        missing = getattr(injector, "last_missing_sections", None) or []
        return (
            ui_strings.INJECT_PARTIAL.format(
                sections=_and_list([section.capitalize() for section in missing]),
                button=ui_strings.BUTTON_COPY_AND_INJECT,
            ),
            "inject_partial",
        )
    if getattr(injector, "last_result", None) == "refused_clipboard":
        return ui_strings.INJECT_CLIPBOARD_BUSY, "inject_clipboard_busy"
    return None


def _and_list(names):
    if len(names) <= 1:
        return "".join(names)
    return "%s and %s" % (", ".join(names[:-1]), names[-1])


def inject_note(
    injector, calibration, note, on_fallback=None, analytics=None, source=None,
    exam_id=None, request_id=None, on_message=None,
):
    """Inject a note into AVImark: per-box when calibrated, else single-block.

    Shared by the mobile Inject path, the History window's Inject, and the
    hotkey flyout so they place the note the same way. ``note`` is anything with
    ``subjective``/``objective``/``assessment``/``plan`` attributes (a SoapNote
    or an Exam). Per-box degrades to a single-block paste when the calibration
    can't be resolved; if no AVImark chart is safely targetable the inject
    refuses and ``on_fallback`` (the Safety Flyout) is offered the note instead.
    Returns whether the note landed in AVImark. Reports how it landed as an
    ``injection_completed`` event tagged with ``source`` and the exam/request ids.
    """
    soap_text = format_soap_text(note)
    if calibration is not None:
        # Per-box: paste each section straight into its calibrated AVImark box.
        # Degrades gracefully -- if the boxes can't be resolved it still lands
        # the whole note as one block (soap_text) into the focused box, and only
        # returns False when no AVImark chart is safely targetable.
        injected = injector.focus_and_inject_fields_calibrated(
            section_fields(note), calibration, soap_text
        )
    else:
        injected = injector.focus_and_inject(soap_text)
    partial = getattr(injector, "last_result", None) == "partial_per_box"
    if not injected and on_message is not None:
        notice = _inject_notice(injector, partial)
        if notice is not None:
            on_message(*notice)
    if not injected and not partial and on_fallback is not None:
        # A partial inject gets no safety flyout: its paste is the whole note in one
        # block, which on top of the boxes that already landed is a worse mess to
        # unpick than a missing section. The message says to click Inject again.
        on_fallback(soap_text)
    (analytics or NullAnalytics()).capture(
        "injection_completed",
        injection_properties(
            source,
            injector.last_result,
            injected,
            calibrated=calibration is not None,
            fallback_flyout_shown=not injected and not partial and on_fallback is not None,
            exam_id=exam_id,
            request_id=request_id,
            box_report=injector.last_box_report,
        ),
    )
    return injected


def _point_in_window(window, x, y):
    """Whether screen point (x, y) falls inside a Tk window's current bounds.

    Used during calibration to ignore clicks on our own instruction window.
    Best-effort: if the geometry can't be read, treat the point as outside.
    """
    try:
        left = window.winfo_rootx()
        top = window.winfo_rooty()
        right = left + window.winfo_width()
        bottom = top + window.winfo_height()
    except Exception:
        return False
    return left <= x <= right and top <= y <= bottom


def _click_is_on_window(window, x, y):
    """Whether a global click at screen point (x, y) landed on our Tk ``window``.

    Used during calibration to ignore clicks on our own instruction window so
    they aren't mistaken for an AVImark box. Hit-tests with ``WindowFromPoint``,
    which works in physical pixels -- the same space pynput reports and
    ``capture_calibration_box`` uses -- so it stays correct under Windows display
    scaling (where Tk's logical geometry wouldn't line up) and also covers the
    window's title bar and borders. Falls back to a geometric bounds check where
    Win32 isn't available.
    """
    try:
        # Physical pixels so the point resolves to the right window on a
        # non-primary-DPI monitor (same reason as capture_calibration_box).
        with dpi.physical_pixels():
            clicked_root = win32gui.GetAncestor(win32gui.WindowFromPoint((x, y)), _GA_ROOT)
            our_root = win32gui.GetAncestor(window.winfo_id(), _GA_ROOT)
        return clicked_root == our_root
    except Exception:
        return _point_in_window(window, x, y)


def run_on_main_thread(tk_root, fn):
    # Tkinter widgets may only be created on the thread running the mainloop.
    # Pipeline/offline-queue callbacks fire from background threads, so
    # marshal the work over via the thread-safe Tk event queue instead of
    # calling into Tk directly (which can hang indefinitely on some platforms).
    if threading.current_thread() is threading.main_thread():
        fn()
    else:
        tk_root.after(0, fn)


def _load_in_background(tk_root, load, on_loaded, on_failed):
    # Run a blocking read (History's backend fetch) on a worker thread so the Tk
    # loop -- and the splash's X -- stays live, then hand the result back on it.
    def work():
        try:
            result = load()
        except Exception as exc:
            tk_root.after(0, lambda: on_failed(exc))
            return
        tk_root.after(0, lambda: on_loaded(result))

    threading.Thread(target=work, daemon=True).start()


FOLLOW_ACTIVE_INTERVAL_MS = 250


def follow_active_avimark(tk_root, injector, window, interval_ms=FOLLOW_ACTIVE_INTERVAL_MS):
    # While a flyout / history window is open, keep re-capturing whichever
    # AVImark chart the vet is in, so "Copy & Inject" follows their latest
    # navigation and pastes into the chart they most recently switched to --
    # even with several AVImark windows open. Re-arms itself on the Tk event
    # loop and stops on its own once the window is gone.
    def track():
        if not window.winfo_exists():
            return
        injector.track_active_window()
        tk_root.after(interval_ms, track)

    tk_root.after(interval_ms, track)


CALIBRATION_FOREGROUND_INTERVAL_MS = 300


def keep_window_foreground(
    tk_root, window, interval_ms=CALIBRATION_FOREGROUND_INTERVAL_MS
):
    # Keep a Tk window on top of everything until it closes. AVImark becomes the
    # foreground window each time the vet clicks one of its boxes, which on Windows
    # can let it cover a plain topmost Toplevel; re-assert topmost and lift the
    # window on a timer so the calibration prompt stays visible through all four
    # clicks. Re-arms on the Tk event loop and stops on its own once the window is
    # gone (closed after the fourth box is captured).
    def tick():
        if not window.winfo_exists():
            return
        try:
            window.attributes("-topmost", True)
            window.lift()
        except tk.TclError:
            return
        tk_root.after(interval_ms, tick)

    tk_root.after(interval_ms, tick)


def show_flyout(
    tk_root,
    injector,
    soap_text,
    on_open_history=None,
    analytics=None,
    patient_name=None,
    get_calibration=None,
    on_message=None,
):
    # Seed the target with the chart in front right now (before the flyout takes
    # focus); follow_active_avimark then keeps it current as the vet navigates.
    injector.remember_active_window()
    analytics = analytics or NullAnalytics()

    get_calibration = get_calibration or (lambda: None)

    def on_copy_and_inject(text):
        # The flyout is a clicked window, so AVImark isn't foreground; actively
        # raise it and paste rather than using the strict inject() guard (which
        # is for the automatic post-hotkey path where AVImark is still focused).
        # ``text`` is the note as currently shown, so an edit made here isn't lost.
        analytics.capture("flyout_action", {"action": "copy_inject"})
        note = parse_soap_text(text)
        if note is not None:
            # Placed like History's inject: per box when calibrated, else one block
            # (the parsed note formats back to exactly ``text``).
            inject_note(
                injector,
                get_calibration(),
                note,
                analytics=analytics,
                source="flyout",
                on_message=on_message,
            )
        else:
            # The vet edited the section headers away, so the text can't be split
            # into boxes: paste it as one block.
            injected = injector.focus_and_inject(text)
            analytics.capture(
                "injection_completed",
                injection_properties("flyout", injector.last_result, injected),
            )
        flyout.destroy()

    def on_copy_to_clipboard(text):
        clipboard.copy(text)
        analytics.capture("flyout_action", {"action": "copy"})
        flyout.destroy()

    open_history = None
    if on_open_history is not None:
        # Close the transient popup as we hand the vet over to the full history
        # window (where they can read the transcript and older notes).
        def open_history():
            analytics.capture("flyout_action", {"action": "open_history"})
            flyout.destroy()
            on_open_history()

    flyout = FlyoutWindow(
        master=tk_root,
        soap_text=soap_text,
        on_copy_and_inject=on_copy_and_inject,
        on_copy_to_clipboard=on_copy_to_clipboard,
        on_open_history=open_history,
        patient_name=patient_name,
    )
    follow_active_avimark(tk_root, injector, flyout)
    return flyout


def show_history(
    tk_root,
    injector,
    history_store,
    on_regenerate=None,
    on_inject=None,
    on_copy=None,
    initial_appointments=None,
    select=None,
):
    injector.remember_active_window()
    # Inject one animal's (already-persisted) note; the window hands over the
    # structured exam so build_app's callback can place it per-box via the
    # calibration. A single-block default keeps direct callers working.
    on_inject = on_inject or (lambda note: injector.focus_and_inject(note.soap_text))
    window = HistoryWindow(
        master=tk_root,
        load_appointments=history_store.list_appointments,
        on_copy_and_inject=on_inject,
        on_copy_to_clipboard=on_copy or (lambda soap_text: clipboard.copy(soap_text)),
        on_save=lambda appointment_id, transcript, exams: history_store.save_appointment(
            appointment_id, transcript=transcript, exams=exams
        ),
        on_delete=history_store.delete_appointment,
        on_regenerate=on_regenerate,
        on_retry=history_store.retry,
        on_complete_notes=history_store.complete_notes,
        initial_appointments=initial_appointments,
        select=select,
    )
    follow_active_avimark(tk_root, injector, window)
    return window


def _message_reason(message):
    # Which kind of pipeline message this is, for analytics (never the text).
    if message == ui_strings.NOTE_PENDING_MESSAGE:
        return "note_pending"
    return "error"


def build_app(config=None, tk_root=None, analytics=None):
    config = config or Config.load(CONFIG_PATH)
    tk_root = tk_root or tk.Tk()
    tk_root.withdraw()
    apply_window_icon(tk_root)
    # Metadata-only usage events (see analytics.py); off without a key.
    analytics = analytics if analytics is not None else DesktopAnalytics(config)
    # A scrubbed copy of the diagnostic log lines goes to PostHog too (see
    # log_forwarding.py), so a misbehaving inject at a clinic can be read remotely.
    log_forwarding.install(
        logging.getLogger(LOGGER_NAME),
        log_forwarding.PostHogLogHandler(
            analytics.capture, prefix=LOGGER_NAME, loggers=DIAGNOSTIC_LOGGERS
        ),
    )

    recorder = AudioRecorder()
    api_client = ApiClient(
        config.api_endpoint,
        config.api_timeout_seconds,
        config.api_key,
        generate_timeout_seconds=config.api_generate_timeout_seconds,
        # Every request names the analytics user, so the backend's events
        # (saves, regenerations, timings) land on the same person.
        extra_headers=analytics.request_headers,
    )
    injector = AvimarkInjector(title_marker=config.target_window_matcher)
    # The live AVImark box calibration (None until the vet calibrates). Held in a
    # mutable cell so Settings / the calibration flow can swap it in without
    # rebuilding the app, same pattern as current_config below.
    current_calibration = {"value": _load_calibration(config)}
    # The shared exam history lives on the backend (the same records the mobile
    # app reads); a local cache keeps History usable through a brief outage.
    history_store = BackendHistoryStore(api_client)

    def regenerate_from_transcript(transcript, appointment_id=None):
        # Blocking backend call; HistoryWindow runs this on a worker thread and
        # marshals the result back to the Tk loop itself. Returns one note per
        # animal heard, so the window can pick the selected animal's own note.
        return api_client.regenerate_appointment(transcript, appointment_id=appointment_id)

    def copy_from_history(soap_text):
        clipboard.copy(soap_text)
        analytics.capture("note_copied", {"source": "history"})

    # The open History window, if any: opening it again (tray click, desktop
    # icon) raises that window rather than stacking a second one.
    history_window = {"value": None}
    # The splash of an open still under way: its update() can run queued Tk
    # callbacks (a second-launch request, a tray click) that open History again.
    history_loading = {"value": None}

    def open_history(
        opened_from="tray", loading=None, quit_on_cancel=False, appointment_id=None,
        exam_id=None,
    ):
        # ``quit_on_cancel``: this open is the one a launch started the app for,
        # so closing its splash means "never mind" -- quit (and stop the backend)
        # rather than leave the app running in the tray.
        # ``appointment_id``/``exam_id``: open on that recording and animal.
        analytics.capture("history_opened", {"opened_from": opened_from})
        select = (appointment_id, exam_id) if appointment_id is not None else None
        window = history_window["value"]
        if window is not None and window.winfo_exists():
            if loading is not None:
                loading.close()
            if select is not None:
                window.select_appointment(*select)
            window.deiconify()
            window.lift()
            window.focus_force()
            return
        if history_loading["value"] is not None:
            history_loading["value"].lift()
            return
        # The splash covers the backend history fetch, which runs off the Tk
        # thread so the splash's X works while it's under way.
        if loading is None:
            loading = LoadingWindow(tk_root)
        history_loading["value"] = loading

        def cancelled():
            history_loading["value"] = None
            logger.info("History open cancelled from the splash")
            if quit_on_cancel:
                tray_app.quit()

        def loaded(appointments):
            if loading.cancelled:
                return
            try:
                _build_history_window(appointments, select)
            finally:
                history_loading["value"] = None
                loading.close()

        def failed(exc):
            history_loading["value"] = None
            loading.close()
            logger.error("could not load History (%s)", type(exc).__name__)

        loading.on_cancel = cancelled
        loading.show()
        if loading.cancelled:  # its update() ran an X click already queued
            return
        _load_in_background(tk_root, history_store.list_appointments, loaded, failed)

    def _build_history_window(appointments, select=None):
        history_window["value"] = show_history(
            tk_root,
            injector,
            history_store,
            on_regenerate=regenerate_from_transcript,
            # Inject the note currently selected/edited in History the same way
            # the mobile Inject does: per-box when calibrated, with the Safety
            # Flyout as the fallback when no chart is safely targetable.
            on_inject=lambda note: inject_note(
                injector,
                current_calibration["value"],
                note,
                on_fallback=lambda text: show_note_flyout(
                    text,
                    reason="inject_refused",
                    patient_name=getattr(note, "patient_name", None),
                ),
                on_message=show_message,
                analytics=analytics,
                source="history",
                exam_id=getattr(note, "id", None),
            ),
            on_copy=copy_from_history,
            initial_appointments=appointments,
            select=select,
        )

    # A note flyout also offers an "Open History" button. Errors and status
    # notices don't use show_flyout at all -- they go through show_message.
    # ``reason`` says why the note popped up (for analytics only).
    def show_note_flyout(soap_text, reason, patient_name=None):
        analytics.capture("flyout_shown", {"kind": "note", "reason": reason})
        show_flyout(
            tk_root,
            injector,
            soap_text,
            on_open_history=lambda: open_history(opened_from="flyout"),
            analytics=analytics,
            patient_name=patient_name,
            get_calibration=lambda: current_calibration["value"],
            on_message=show_message,
        )

    def show_message(text, reason):
        # A status notice, not a note: message-only, so it has no Copy & Inject
        # and its text can never be pasted into a patient's chart. Only the
        # reason is reported, never the text (errors carry backend bodies).
        analytics.capture("flyout_shown", {"kind": "message", "reason": reason})
        return FlyoutWindow(
            master=tk_root,
            soap_text=text,
            on_copy_and_inject=lambda text: None,
            on_copy_to_clipboard=lambda text: None,
            message_only=True,
        )

    def show_offline_note(soap_note, count):
        # A queued recording that covers several animals opens History on it
        # (one note per animal); a single note gets the usual flyout.
        if count is not None and count > 1:
            open_history(
                opened_from="offline_note",
                appointment_id=soap_note.appointment_id,
                exam_id=soap_note.exam_id,
            )
        else:
            show_note_flyout(
                format_soap_text(soap_note),
                reason="offline_note",
                patient_name=soap_note.patient_name,
            )

    offline_queue = OfflineQueue(
        api_client=api_client,
        on_note_ready=lambda soap_note, count: run_on_main_thread(
            tk_root, lambda: show_offline_note(soap_note, count)
        ),
        on_gave_up=lambda exam_id: run_on_main_thread(
            tk_root,
            lambda: show_message(ui_strings.NOTE_PENDING_GAVE_UP_MESSAGE, reason="gave_up"),
        ),
        analytics=analytics,
    )

    def handle_remote_injection(request):
        # A mobile "Inject into AVImark" tap: build the note text from the exam
        # the backend attached to the request, then reuse the exact same safety
        # path as the flyout's Copy & Inject -- actively raise AVImark and paste
        # only into a genuinely-targetable chart. If we can't safely target one
        # (no AVImark window, or several open with no remembered chart),
        # focus_and_inject refuses; fall back to the Safety Flyout with the note
        # ready rather than risk the wrong patient's chart. Runs on the main
        # thread (marshalled below) because it touches Win32 and Tk.
        exam = request.get("exam") or {}
        note = SoapNote(
            subjective=exam.get("subjective", ""),
            objective=exam.get("objective", ""),
            assessment=exam.get("assessment", ""),
            plan=exam.get("plan", ""),
            transcript=exam.get("transcript", ""),
            patient_name=exam.get("patient_name"),
        )
        inject_note(
            injector,
            current_calibration["value"],
            note,
            on_fallback=lambda text: show_note_flyout(
                text, reason="inject_refused", patient_name=note.patient_name
            ),
            on_message=show_message,
            analytics=analytics,
            source="remote",
            exam_id=request.get("exam_id"),
            request_id=request.get("id"),
        )

    injection_poller = InjectionPoller(
        api_client=api_client,
        on_injection=lambda request: run_on_main_thread(
            tk_root, lambda: handle_remote_injection(request)
        ),
    )

    # Hotkey pressed while the previous note is still generating: tell the vet
    # rather than silently ignore it. Message-only (no copy/inject), and at most
    # one open at a time so repeated presses don't stack windows.
    busy_notice = {"window": None}

    def show_busy_notice():
        window = busy_notice["window"]
        if window is not None and window.winfo_exists():
            return
        busy_notice["window"] = show_message(
            ui_strings.STILL_PROCESSING_PREVIOUS_NOTE, reason="busy"
        )

    pipeline = Pipeline(
        recorder=recorder,
        api_client=api_client,
        injector=injector,
        on_flyout_needed=lambda soap_text, patient_name=None: run_on_main_thread(
            tk_root,
            lambda: show_note_flyout(
                soap_text, reason="inject_refused", patient_name=patient_name
            ),
        ),
        # Several animals in one recording: open History on it, no paste.
        on_appointment_ready=lambda appointment_id, exam_id: run_on_main_thread(
            tk_root,
            lambda: open_history(
                opened_from="hotkey", appointment_id=appointment_id, exam_id=exam_id
            ),
        ),
        # Errors and status messages are not notes: message-only, so they can
        # never be pasted into a chart (and need no AVImark window tracking).
        on_error=lambda message: run_on_main_thread(
            tk_root, lambda: show_message(message, reason=_message_reason(message))
        ),
        offline_queue=offline_queue,
        on_busy=lambda: run_on_main_thread(tk_root, show_busy_notice),
        # Per-box placement for the hotkey's paste too, from the live calibration.
        get_calibration=lambda: current_calibration["value"],
        analytics=analytics,
    )

    tray_app = TrayApp(
        pipeline=pipeline,
        on_show_note=lambda soap_text, patient_name=None: run_on_main_thread(
            tk_root,
            lambda: show_note_flyout(
                soap_text, reason="tray_last_note", patient_name=patient_name
            ),
        ),
        on_show_appointment=lambda appointment_id: run_on_main_thread(
            tk_root,
            lambda: open_history(opened_from="tray_last_note", appointment_id=appointment_id),
        ),
        on_show_history=lambda: run_on_main_thread(tk_root, open_history),
    )
    pipeline.on_state_change = lambda state: tray_app.update_icon_for_state()
    # Main-thread only (run() calls it from the Tk loop for a desktop-icon launch).
    tray_app.open_history = open_history
    tray_app.attach_offline_queue(offline_queue)
    tray_app.attach_injection_poller(injection_poller)

    # On the packaged clinic appliance the desktop app also owns the backend's
    # lifecycle: it launches the bundled backend exe and relaunches it if it
    # dies, so one autostart entry (this app) brings the whole stack up after a
    # reboot. In a dev checkout there's no bundled exe, so the supervisor stays
    # off and the separately-run backend (setup.ps1 / uv run) is left alone.
    backend_exe = find_bundled_backend()
    backend_supervisor = BackendSupervisor(
        launch=default_backend_launch(backend_exe) if backend_exe else None
    )
    tray_app.attach_backend_supervisor(backend_supervisor)
    tray_app.attach_tk_root(tk_root)
    tray_app.attach_analytics(analytics)

    def dispatch_hotkey_trigger():
        # tray_app.on_hotkey_triggered() runs the full pipeline synchronously,
        # including the blocking backend call. HotkeyListener invokes this
        # callback directly on the OS-level global keyboard hook thread, and a
        # slow low-level keyboard hook stalls key delivery system-wide until
        # it returns -- any real keypresses during that stall get queued by
        # Windows and replayed once we return, which can re-fire the hotkey
        # without the user actually holding it down at that moment. Hand the
        # work off to a worker thread so the hook callback returns instantly.
        threading.Thread(target=tray_app.on_hotkey_triggered, daemon=True).start()

    hotkey_listener = HotkeyListener(
        on_trigger=dispatch_hotkey_trigger, hotkey=config.hotkey
    )
    tray_app.attach_hotkey_listener(hotkey_listener)

    current_config = {"value": config}

    def apply_settings(new_config):
        old_config = current_config["value"]
        new_config.save(CONFIG_PATH)
        api_client.endpoint = new_config.api_endpoint
        api_client.timeout_seconds = new_config.api_timeout_seconds
        api_client.generate_timeout_seconds = new_config.api_generate_timeout_seconds
        api_client.api_key = new_config.api_key
        injector.title_marker = new_config.target_window_matcher
        hotkey_listener.update_hotkey(new_config.hotkey)
        current_calibration["value"] = _load_calibration(new_config)
        if new_config.launch_on_startup:
            autostart.enable(autostart.default_launch_command())
        else:
            autostart.disable()
        current_config["value"] = new_config
        analytics.reconfigure(new_config)
        # Field names only -- never values (the API key, the user id).
        changed = sorted(
            name
            for name, value in asdict(new_config).items()
            if value != getattr(old_config, name)
        )
        analytics.capture("settings_saved", {"fields_changed": changed})

    def open_settings():
        SettingsWindow(master=tk_root, config=current_config["value"], on_save=apply_settings)

    def apply_calibration(calibration):
        # Persist the finished calibration and make it live for the next inject,
        # without rebuilding the app. Runs on the main thread (the calibration
        # controller's clicks are marshalled there).
        new_config = replace(
            current_config["value"], avimark_calibration=calibration.to_dict()
        )
        new_config.save(CONFIG_PATH)
        current_config["value"] = new_config
        current_calibration["value"] = calibration
        logger.info("AVImark calibration saved")

    def start_calibration():
        # One-time setup: a small always-on-top window prompts the vet to click in
        # each SOAP box; a global mouse hook feeds each click to the controller,
        # which captures the control under the cursor. Both the window and the hook
        # are torn down by close() once all four boxes are captured. Must run on
        # the main thread (Tk + Win32).
        from pynput import mouse

        window = tk.Toplevel(tk_root)
        window.title(ui_strings.CALIBRATION_TITLE)
        window.attributes("-topmost", True)
        label = tk.Label(window, text="", justify="left", padx=20, pady=20, wraplength=360)
        label.pack()
        # Park the prompt in the bottom-right corner, away from the top-left where
        # AVImark's note window sits -- otherwise, on a small screen, this window
        # lands on top of a box and the click-filter below silently swallows every
        # click there (calibration looks frozen). It stays draggable if it still
        # overlaps (e.g. a maximized AVImark). Size must be realised first.
        window.update_idletasks()
        x, y = prompt_window_position(
            window.winfo_screenwidth(),
            window.winfo_screenheight(),
            window.winfo_width(),
            window.winfo_height(),
        )
        window.geometry(f"+{x}+{y}")
        # Keep the prompt on top through all four clicks: each click into AVImark
        # makes it the foreground window, which can otherwise cover this Toplevel.
        keep_window_foreground(tk_root, window)

        listener = {"value": None}
        # For analytics: how the calibration went (counts and timing only).
        progress = {
            "started_at": time.monotonic(),
            "boxes_captured": 0,
            "invalid_restarts": 0,
            "prompt_clicks": 0,
        }
        analytics.capture(
            "calibration_started",
            {"is_recalibration": current_calibration["value"] is not None},
        )

        def duration_ms():
            return int((time.monotonic() - progress["started_at"]) * 1000)

        def prompt(section, done, total):
            progress["boxes_captured"] = done
            label.config(
                text=ui_strings.calibration_prompt(section, done, total)
            )

        def warn_prompt_covered():
            progress["prompt_clicks"] += 1
            label.config(text=ui_strings.CALIBRATION_PROMPT_COVERED)

        def warn_calibration_invalid():
            progress["invalid_restarts"] += 1
            progress["boxes_captured"] = 0
            analytics.capture("calibration_invalid", {"attempt": progress["invalid_restarts"]})
            label.config(text=ui_strings.CALIBRATION_RETRY)

        def close():
            if listener["value"] is not None:
                listener["value"].stop()
            window.destroy()

        def save(calibration):
            apply_calibration(calibration)
            analytics.capture(
                "calibration_completed",
                {
                    "duration_ms": duration_ms(),
                    "invalid_restarts": progress["invalid_restarts"],
                    "prompt_clicks": progress["prompt_clicks"],
                    # The captured control classes (e.g. TDBRichEdit) -- names only.
                    "box_classes": {
                        section: box.class_name for section, box in calibration.boxes.items()
                    },
                },
            )

        def closed_by_vet():
            # The vet closed the prompt (X) before finishing. Stop the global
            # mouse hook too -- otherwise it keeps capturing every click.
            analytics.capture(
                "calibration_abandoned",
                {
                    "boxes_captured": progress["boxes_captured"],
                    "duration_ms": duration_ms(),
                    "invalid_restarts": progress["invalid_restarts"],
                },
            )
            close()

        window.protocol("WM_DELETE_WINDOW", closed_by_vet)

        controller = CalibrationController(
            capture=injector.capture_calibration_box,
            save=save,
            prompt=prompt,
            close=close,
            warn=warn_prompt_covered,
            invalid=warn_calibration_invalid,
        )

        def on_click(x, y, button, pressed):
            # Capture the box on a left-button *press*. A click that lands on our
            # own instruction window isn't a box -- but rather than drop it
            # silently (which made calibration look frozen when the window covered
            # a box), tell the vet to drag the window aside. The click still falls
            # through to whatever is underneath either way.
            if not pressed or button != mouse.Button.left:
                return
            if _click_is_on_window(window, x, y):
                run_on_main_thread(tk_root, controller.on_click_on_prompt)
                return
            run_on_main_thread(tk_root, lambda: controller.on_click(x, y))

        listener["value"] = mouse.Listener(on_click=on_click)
        listener["value"].start()
        controller.start()

    tray_app.on_calibrate = lambda: run_on_main_thread(tk_root, start_calibration)

    # The tray menu fires on the pystray icon thread, so -- like on_show_note /
    # on_show_history above -- constructing the Tk window must be marshalled onto
    # the main thread; a direct Tk construction from the tray thread deadlocks
    # (hard-to-kill hang, no traceback), especially while another window's
    # follow_active_avimark after-loop is keeping the Tcl interpreter busy.
    tray_app.on_open_settings = lambda: run_on_main_thread(tk_root, open_settings)

    analytics.capture(
        "app_started",
        {
            "calibrated": current_calibration["value"] is not None,
            "launch_on_startup": config.launch_on_startup,
        },
    )
    return tray_app, hotkey_listener, tk_root


def start(tk_root, autostarted, splash=None, instance_lock=None):
    """Build and run the app; called by ``launcher.run()`` once it holds the lock.

    ``splash`` is the launcher's "Vet Soap Notetaker" window (None for a quiet
    autostart), shown before this module's heavy imports; History's first open
    takes it over and closes it. ``instance_lock`` is only held here so the
    single-instance lock lives as long as the app.
    """
    # A request left from before this start (a crash) would pop History up later.
    activation = ActivationWatcher(
        get_appdata_base_dir() / ACTIVATION_FILE_NAME,
        on_activate=lambda: tray_app.open_history(opened_from="second_launch"),
    )
    activation.clear()
    logger.info("Vet Soap Notetaker starting up")
    try:
        tray_app, hotkey_listener, tk_root = build_app(tk_root=tk_root)
        # Report uncaught errors (type + stack only) to PostHog's Error Tracking.
        tray_app.analytics.install_crash_capture(tk_root)
        if splash is not None:
            # The vet may have closed the splash while the app was being built:
            # stop here, before the backend or any listener is started.
            splash.update()
            if splash.cancelled:
                logger.info("splash closed during startup; not starting")
                return
        # Bring the backend up first (no-op in dev) so it's listening before the
        # pollers below start reaching for it.
        tray_app.backend_supervisor.start()
        hotkey_listener.start()
        tray_app.offline_queue.start()
        tray_app.injection_poller.start()
        logger.info("offline retry queue and remote-injection poller started, ready for hotkey")
        # Run the tray icon on its own thread so the main thread is free to run
        # the Tk mainloop, which is required for flyout/settings windows to be
        # created safely (Tk calls from other threads must go through the
        # mainloop, see run_on_main_thread above).
        tray_app.icon.run_detached()
    except BaseException:
        if splash is not None:
            splash.close()
        raise
    if sys.platform == "win32":
        try:
            # Entries written before AUTOSTART_FLAG existed would open History at login.
            autostart.add_autostart_flag()
        except OSError:
            logger.warning("could not update the autostart entry", exc_info=True)
    activation.watch(tk_root)
    if not autostarted:
        tk_root.after(
            0,
            lambda: tray_app.open_history(
                opened_from="launch", loading=splash, quit_on_cancel=True
            ),
        )
    tk_root.mainloop()


def run(argv=None):
    # The real entrypoint is launcher.run() (the exe's script); kept so
    # `python -m vet_soap_notetaker.main` and older autostart entries still work.
    from vet_soap_notetaker import launcher

    launcher.run(argv=argv)


if __name__ == "__main__":
    run()
