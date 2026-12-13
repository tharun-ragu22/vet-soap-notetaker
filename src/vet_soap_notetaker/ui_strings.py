"""User-facing UI strings.

Defined once here and referenced everywhere -- production widgets and the tests
that assert on them -- so a label can't drift out of sync between the code that
renders it and the code that checks for it.
"""

# Window titles
FLYOUT_WINDOW_TITLE = "Vet Soap Notetaker"
# A note for a named animal (one recording can hold several).
FLYOUT_WINDOW_TITLE_FOR_PATIENT = "Vet Soap Notetaker — {name}"
FLYOUT_PATIENT_HEADER = "Patient: {name}"
HISTORY_WINDOW_TITLE = "Vet Soap Notetaker History"
SETTINGS_WINDOW_TITLE = "Vet Soap Notetaker Settings"
CALIBRATION_TITLE = "Calibrate AVImark Boxes"

# Splash shown while the History window loads (launch, icon click, tray click)
SPLASH_TITLE = "Vet Soap Notetaker"
SPLASH_LOADING_MESSAGE = "Opening History…"

# Human-readable name per SOAP section, for the calibration prompt.
_SECTION_LABELS = {
    "subjective": "Subjective",
    "objective": "Objective",
    "assessment": "Assessment",
    "plan": "Plan",
}


def calibration_prompt(section, done, total):
    """Instruction shown while calibrating one box (done = boxes already captured)."""
    label = _SECTION_LABELS.get(section, section)
    return (
        f"Box {done + 1} of {total}: with AVImark's note window open, "
        f"click inside the {label} box."
    )

# Shown when a calibration click lands on this prompt window itself (it was
# covering the box) -- so the click isn't silently swallowed.
CALIBRATION_PROMPT_COVERED = (
    "⚠ This window is covering the box. Drag it out of the way, "
    "then click inside the box."
)

# Shown when the four clicks all captured the same control (usually a multi-monitor
# display mismatch), so the calibration is discarded and restarted.
CALIBRATION_RETRY = (
    "⚠ That didn't capture four separate boxes — this can happen across two "
    "monitors. Let's start over: click inside the Subjective box."
)

# Shown when the hotkey is pressed while the previous recording is still being
# turned into a note -- a new recording can't start until it's done.
STILL_PROCESSING_PREVIOUS_NOTE = (
    "Still generating the previous SOAP note. Wait for the tray icon to turn "
    "green, then press the hotkey again to start the next recording."
)

# Shown when the backend saved the recording's transcript but couldn't generate
# the note yet (HTTP 202); the offline queue keeps retrying the note alone.
NOTE_PENDING_MESSAGE = (
    "The recording was transcribed and saved, but the SOAP note couldn't be "
    "generated yet. It will retry automatically and pop up when ready -- it's "
    "also in History."
)

# Shown when the AI service turned the request away because it is busy (HTTP 503
# from the backend, with a reason). Three different situations, and the advice
# differs: a per-minute limit frees up within about a minute, a 5xx is capacity
# and clears sooner, but a *daily* quota doesn't reset until midnight Pacific --
# so that one must never say "try again shortly", or the vet retries all day.
# Every one of them ends with the recording's safety, which is always true here:
# the pipeline archives the WAV and queues it before the message is shown.
SERVICE_SAVED_SUFFIX = (
    "The recording is saved and will be sent again automatically."
)
SERVICE_RATE_LIMITED_MESSAGE = (
    "The AI service received too many requests. Try again in about {seconds} "
    "seconds. " + SERVICE_SAVED_SUFFIX
)
SERVICE_QUOTA_EXHAUSTED_MESSAGE = (
    "This clinic's AI account has used up today's requests, so no more notes "
    "can be generated until it resets at midnight Pacific time. "
    + SERVICE_SAVED_SUFFIX
)
SERVICE_OVERLOADED_MESSAGE = (
    "The AI service is busy. Try again in about {seconds} seconds. "
    + SERVICE_SAVED_SUFFIX
)

# Used when the backend answered 503 but sent no Retry-After (an older build).
# 60s is the per-minute window's upper bound, so waiting it out always clears a
# rate limit; a 5xx is capacity rather than a quota and usually clears sooner.
_DEFAULT_WAIT_SECONDS = {"rate_limited": 60, "overloaded": 30}
_SERVICE_BUSY_MESSAGES = {
    "rate_limited": SERVICE_RATE_LIMITED_MESSAGE,
    "quota_exhausted": SERVICE_QUOTA_EXHAUSTED_MESSAGE,
    "overloaded": SERVICE_OVERLOADED_MESSAGE,
}


def service_busy_message(error) -> str | None:
    """Plain words for a backend that refused because the AI service is busy.

    None for every other failure, so the caller keeps whatever it says today. Reads the
    status and reason the backend sent rather than its body: interpolating that put
    ``backend returned 503: {"error": ...}`` on screen, JSON braces and all.
    """
    if getattr(error, "status", None) != 503:
        return None
    template = _SERVICE_BUSY_MESSAGES.get(getattr(error, "reason", None))
    if template is None:
        return None
    seconds = getattr(error, "retry_after", None) or _DEFAULT_WAIT_SECONDS.get(error.reason)
    return template.format(seconds=seconds)


def describe_error(error) -> str:
    """A backend failure as the vet should read it, for the dialogs that interpolate one.

    The busy sentence when it is that, otherwise the error's own text, which is what these
    dialogs have always shown.
    """
    return service_busy_message(error) or str(error)


# Shown when the offline queue stops retrying a pending note (the provider kept
# failing). The exam and its transcript stay in History for a manual retry.
NOTE_PENDING_GAVE_UP_MESSAGE = (
    "A SOAP note still couldn't be generated after several tries. The "
    "transcript is saved: open History, select the note, and use "
    "Regenerate from Transcript."
)

# Tray menu items
MENU_OPEN_LAST_SOAP_NOTE = "Open Last SOAP Note"
MENU_VIEW_HISTORY = "View History"
MENU_SETTINGS = "Settings"
MENU_CALIBRATE_AVIMARK = "Calibrate AVImark Boxes…"
MENU_QUIT = "Quit"

# Buttons
BUTTON_COPY_AND_INJECT = "Copy & Inject to AVImark"
BUTTON_COPY_SOAP_NOTE = "Copy SOAP Note"
BUTTON_OPEN_HISTORY = "Open History"
BUTTON_DELETE_APPOINTMENT = "Delete Appointment"
BUTTON_REMOVE_ANIMAL = "Remove Animal"
BUTTON_RETRY = "Retry"
BUTTON_GENERATE_NOTES_NOW = "Generate Notes Now"
BUTTON_BUSY = "Working…"
# Shown on the inject button while the note is going into AVImark's boxes. Distinct
# from BUTTON_BUSY, which History uses for its backend calls.
BUTTON_INJECTING = "Injecting…"

# Shown when some boxes took their section and some didn't. Naming the sections and
# the recovery matters: a re-inject is select-all-then-paste, so clicking again
# rewrites the boxes that landed with the same text and fills the ones that didn't --
# the vet's natural fear is that it would double the text up.
INJECT_PARTIAL = (
    "{sections} could not be pasted into AVImark - another program was holding the "
    "Windows clipboard.\n\n"
    "Click {button} again to finish. The sections already in the chart will be "
    "rewritten with the same text, not doubled up."
)

# Shown when the clipboard couldn't be had at all. Without this the vet concludes
# AVImark or the note is broken, when the cause is a third program holding the
# clipboard and the fix is to close it.
INJECT_CLIPBOARD_BUSY = (
    "Another program is holding the Windows clipboard, so the note could not be "
    "pasted. It is shown here and saved in History."
)
BUTTON_SAVE_CHANGES = "Save Changes"
BUTTON_REGENERATE = "Regenerate from Transcript"
BUTTON_REGENERATE_BUSY = "Regenerating…"
BUTTON_SAVE = "Save"

# History detail-pane labels
LABEL_SHARED_TRANSCRIPT = "Transcript (shared by every animal)"
LABEL_PATIENT_NAME = "Patient name"
LABEL_HISTORY_SEARCH = "Search by pet name"
# Greyed-out hint inside the empty search box (the label above still says what it searches).
PLACEHOLDER_HISTORY_SEARCH = "Search"
LABEL_SUBJECTIVE = "Subjective"
LABEL_OBJECTIVE = "Objective"
LABEL_ASSESSMENT = "Assessment"
LABEL_PLAN = "Plan"

# Settings field labels
LABEL_API_ENDPOINT = "API Endpoint URL"
LABEL_API_KEY = "API Key / Token"
LABEL_HOTKEY = "Hotkey Combination"
LABEL_TARGET_WINDOW = "Target Window Matcher"
LABEL_ANALYTICS_KEY = "Analytics Project Key (blank = off)"
LABEL_ANALYTICS_USER_ID = "Analytics User ID"
LABEL_ANALYTICS_ENVIRONMENT = "Analytics Environment"
LABEL_ANALYTICS_CLINIC = "Clinic"
LABEL_LAUNCH_ON_STARTUP = "Launch Vet Soap Notetaker on Windows Startup"

# History: one row per appointment (recording), one tab per animal in it.
# An unnamed animal among several is numbered, like the backend and mobile do.
PATIENT_FALLBACK_NAME = "Patient {number}"
HISTORY_ANIMAL_COUNT = "{count} animals"
# Row suffixes for an appointment without finished notes.
HISTORY_STATUS_PROCESSING = "Processing…"
HISTORY_STATUS_FAILED = "Couldn't transcribe"
HISTORY_STATUS_NO_SPEECH = "No speech heard"
HISTORY_STATUS_NOTE_PENDING = "Notes pending"
# The detail shown instead of the tabs for those appointments.
HISTORY_PROCESSING_MESSAGE = "This recording is still being transcribed on the computer."
HISTORY_NO_SPEECH_MESSAGE = "No speech was heard in this recording, so no notes were made."
HISTORY_FAILED_MESSAGE = "This recording couldn't be transcribed. Retry to try again."
HISTORY_NOTE_PENDING_MESSAGE = (
    "The transcript is saved, but the notes are still being generated."
)
HISTORY_ACTION_ERROR_TITLE = "Couldn't finish that"
HISTORY_ACTION_ERROR_MESSAGE = "The backend couldn't do that:\n\n{error}"
SAVE_ERROR_TITLE = "Save failed"
SAVE_ERROR_MESSAGE = "Your changes are still on screen, but weren't saved:\n\n{error}"
SAVE_OFFLINE_TITLE = "Not saved yet"
SAVE_OFFLINE_MESSAGE = (
    "The backend can't be reached, so your changes weren't saved. They're still on "
    "screen; click Save Changes again once it's back."
)

# Delete/remove confirmation dialogs
DELETE_CONFIRM_TITLE = "Delete appointment"
DELETE_CONFIRM_MESSAGE = (
    "Delete this appointment: every animal's SOAP note and the transcript? "
    "This cannot be undone."
)
REMOVE_ANIMAL_CONFIRM_TITLE = "Remove animal"
REMOVE_ANIMAL_CONFIRM_MESSAGE = (
    "Remove {name} from this appointment? It's deleted when you click Save Changes."
)

REGENERATE_EMPTY_TITLE = "Nothing to regenerate"
REGENERATE_EMPTY_MESSAGE = "Add a transcript before regenerating the SOAP note."
REGENERATE_ERROR_TITLE = "Regenerate failed"
REGENERATE_ERROR_MESSAGE = "Could not regenerate the SOAP note:\n\n{error}"

# Shown when the backend heard no speech in the recording (HTTP 422). Nothing
# was saved and it isn't retried -- the same audio would fail the same way.
NO_SPEECH_MESSAGE = (
    "No speech was heard in that recording, so no note was made. Check the "
    "microphone isn't muted. The audio was saved to {path}."
)
