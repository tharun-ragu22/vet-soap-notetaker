import logging
import time

import pywintypes
import win32api
import win32clipboard
import win32con
import win32gui

from vet_soap_notetaker import dpi
from vet_soap_notetaker.avimark_calibration import descriptor_from_capture, match_control
from vet_soap_notetaker.clipboard import to_crlf

AVIMARK_TITLE_MARKER = "AVImark"

# win32con may not carry GA_ROOT on every build; it's a fixed Win32 constant.
_GA_ROOT = getattr(win32con, "GA_ROOT", 2)

# Edit-control messages used to drop a section's text straight into one box
# (fixed Win32 constants; fall back to their literal values if win32con lacks them).
_EM_SETSEL = getattr(win32con, "EM_SETSEL", 0x00B1)
_EM_REPLACESEL = getattr(win32con, "EM_REPLACESEL", 0x00C2)
_WM_PASTE = getattr(win32con, "WM_PASTE", 0x0302)
_WM_GETTEXTLENGTH = getattr(win32con, "WM_GETTEXTLENGTH", 0x000E)

logger = logging.getLogger("vet_soap_notetaker.avimark_injector")

# Logged after a single-block paste. A global Ctrl+V can't tell whether any box
# took the text (it once went nowhere and was still logged as injected), so this
# only says what was done.
_CTRL_V_SENT = "Ctrl+V sent to AVImark (single block; can't confirm the box took it)"

# Only one process may hold the Windows clipboard at a time, and OpenClipboard fails
# straight away rather than waiting -- there's no blocking variant and no OS timeout.
# Anything that *watches* the clipboard takes the lock on every change (Win+V clipboard
# history, a clipboard manager, AVImark itself), so a few milliseconds of contention is
# normal and retrying is the documented way to use it. ~200ms worst case, and the first
# attempt almost always succeeds.
# pywintypes is stubbed as an empty module off Windows (tests/conftest.py), hence the
# getattr fallback, same as the message constants above.
_CLIPBOARD_ERROR = getattr(pywintypes, "error", OSError)
_CLIPBOARD_OPEN_ATTEMPTS = 10
_CLIPBOARD_RETRY_SECONDS = 0.02

# How many times one box's paste is tried before it counts as not having taken the
# text. Two: enough for a lock that cleared, without making a genuinely stuck
# clipboard take four times as long to report.
_BOX_PASTE_ATTEMPTS = 2


class AvimarkInjector:
    def __init__(self, title_marker: str = AVIMARK_TITLE_MARKER):
        self.title_marker = title_marker
        # The specific AVImark window the vet was working in when the flyout
        # appeared. focus_and_inject pastes into this exact window so that,
        # with several patient charts open, the note lands in the right one.
        self.target_hwnd = None
        # How the most recent inject landed, for analytics: "per_box",
        # "single_block", "single_block_fallback" (calibration couldn't be
        # resolved), or "refused_no_window" / "refused_ambiguous" /
        # "refused_not_foreground". None before the first inject.
        self.last_result = None
        # For a per-box inject, how each box was found and filled -- section ->
        # {"class", "match", "chars_sent", "chars_after"}, lengths only, never
        # text. None for any other inject, so analytics never report stale boxes.
        self.last_box_report = None
        # Sections a per-box inject could not fill, in SOAP order -- what the vet is
        # told is missing. Empty when every box took its text.
        self.last_missing_sections = []

    def is_avimark_foreground(self) -> bool:
        hwnd = win32gui.GetForegroundWindow()
        title = win32gui.GetWindowText(hwnd)
        logger.debug("foreground window title: %r", title)
        return self.title_marker.lower() in title.lower()

    def copy_to_clipboard(self, text: str):
        """Put ``text`` on the clipboard with Windows line endings.

        Retries the open while another process holds the clipboard, then re-raises: a
        caller that can't get the clipboard can't paste, and needs to know rather than
        carry on writing boxes that will come back empty.
        """
        self._open_clipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(to_crlf(text), win32clipboard.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()

    def _copy_for_manual_paste(self, text: str) -> bool:
        """Leave ``text`` on the clipboard, answering False if it can't be had.

        Every fallback starts by copying the note for a manual paste -- so when the
        clipboard is what failed, the fallback lands straight back on it. Refusing
        cleanly lets the caller show the safety flyout, which puts the note on screen.
        """
        try:
            self.copy_to_clipboard(text)
        except _CLIPBOARD_ERROR:
            logger.warning("could not leave the note on the clipboard: another program holds it")
            self.last_result = "refused_clipboard"
            return False
        return True

    def _open_clipboard(self):
        """Take the clipboard lock, retrying briefly while someone else holds it.

        Only the open is retried. Once we hold the lock nothing else can take it, so
        retrying the write would risk setting it twice -- and CloseClipboard stays in
        the caller's ``finally``, which is only reached after an open that worked
        (closing a clipboard we don't own is its own error).
        """
        for attempt in range(_CLIPBOARD_OPEN_ATTEMPTS):
            try:
                win32clipboard.OpenClipboard()
                return
            except _CLIPBOARD_ERROR:
                if attempt == _CLIPBOARD_OPEN_ATTEMPTS - 1:
                    logger.warning(
                        "clipboard still held by another program after %d attempts",
                        _CLIPBOARD_OPEN_ATTEMPTS,
                    )
                    raise
                time.sleep(_CLIPBOARD_RETRY_SECONDS)

    def inject(self, text: str) -> bool:
        self.last_box_report = None
        if not self.is_avimark_foreground():
            logger.warning("injection skipped: AVImark is not the foreground window")
            self.last_result = "refused_not_foreground"
            return False
        if not self._copy_for_manual_paste(text):
            return False
        self._send_ctrl_v()
        logger.info(_CTRL_V_SENT)
        self.last_result = "single_block"
        return True

    def find_avimark_windows(self):
        """Return the hwnds of every visible top-level AVImark window.

        Matches the same configured title marker as ``is_avimark_foreground``.
        Ordered as ``EnumWindows`` yields them, i.e. top-most in the Z-order
        first.
        """
        matches = []

        def _collect(hwnd, results):
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd)
                if self.title_marker.lower() in title.lower():
                    results.append(hwnd)
            # Return True so enumeration continues to every top-level window;
            # pywin32 stops the walk the moment the callback returns falsy.
            return True

        win32gui.EnumWindows(_collect, matches)
        return matches

    def find_avimark_window(self):
        """Return one visible top-level AVImark window (top-most), or None."""
        matches = self.find_avimark_windows()
        return matches[0] if matches else None

    def remember_active_window(self):
        """Record the currently-foreground AVImark window as the paste target.

        Called just before a flyout / history window is shown, while the vet's
        AVImark chart is still in front, to seed the target for the common case
        where they inject without navigating away. ``track_active_window`` then
        keeps it current. If the foreground isn't an AVImark window (e.g.
        History was opened from the tray menu), the target is cleared and
        injection falls back to auto-detection. Best-effort: a failing Win32
        call must never break showing the flyout.
        """
        try:
            hwnd = win32gui.GetForegroundWindow()
            title = win32gui.GetWindowText(hwnd)
        except Exception:
            self.target_hwnd = None
            return
        if self.title_marker.lower() in title.lower():
            self.target_hwnd = hwnd
            logger.debug("remembered active AVImark window %s (%r)", hwnd, title)
        else:
            self.target_hwnd = None

    def track_active_window(self):
        """Follow the vet to whichever AVImark chart they switch to.

        Polled on a timer while a flyout / history window is open. If an AVImark
        window is currently in front, it becomes the paste target; otherwise
        (our own flyout is in front, another app, etc.) the last AVImark target
        is left untouched -- so Copy & Inject lands in the chart the vet was
        *most recently* in, following their latest navigation. Best-effort.
        """
        try:
            hwnd = win32gui.GetForegroundWindow()
            title = win32gui.GetWindowText(hwnd)
        except Exception:
            return
        if self.title_marker.lower() in title.lower():
            self.target_hwnd = hwnd

    def _remembered_target(self):
        """The remembered AVImark window if it's still open and still AVImark."""
        hwnd = self.target_hwnd
        if hwnd is None:
            return None
        try:
            if not win32gui.IsWindow(hwnd):
                return None
            title = win32gui.GetWindowText(hwnd)
        except Exception:
            return None
        if self.title_marker.lower() not in title.lower():
            return None
        return hwnd

    def _resolve_target(self, fallback_text: str):
        """Pick *which* AVImark window to paste into (no focus change).

        Prefers the exact window recorded by ``remember_active_window`` (the chart
        the vet was in); if that's gone and several AVImark windows are open we
        can't tell which patient is meant, so we refuse and leave ``fallback_text``
        on the clipboard for a manual Ctrl+V rather than risk the wrong chart.
        Returns the target hwnd, or None if there's no window / it's ambiguous.
        """
        hwnd = self._remembered_target()
        if hwnd is None:
            matches = self.find_avimark_windows()
            if not matches:
                logger.warning("injection skipped: no AVImark window found")
                self.last_result = "refused_no_window"
                return None
            if len(matches) > 1:
                logger.warning(
                    "injection skipped: %d AVImark windows open and none was "
                    "recorded as the active chart; note copied to clipboard for "
                    "manual paste",
                    len(matches),
                )
                if self._copy_for_manual_paste(fallback_text):
                    self.last_result = "refused_ambiguous"
                return None
            hwnd = matches[0]
        return hwnd

    def _raise_window(self, hwnd):
        """Best-effort: un-minimise ``hwnd`` and bring it to the foreground.

        Used before a calibrated paste so the vet sees the chart fill, but the
        message-based paste does not depend on it succeeding, so a failure here is
        swallowed rather than aborting the inject.
        """
        try:
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            logger.debug("could not raise AVImark window %s (continuing)", hwnd)

    def _resolve_and_focus_target(self, fallback_text: str):
        """Locate the AVImark paste target, raise it, and confirm it's foreground.

        For the single-block "Copy & Inject" path, which pastes with a *global*
        Ctrl+V and so genuinely needs AVImark to be the foreground window. Returns
        the target hwnd once AVImark is foreground, or None if we can't safely
        paste (no window, ambiguous, or it wouldn't come to the foreground).
        """
        hwnd = self._resolve_target(fallback_text)
        if hwnd is None:
            return None
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(hwnd)
        if not self.is_avimark_foreground():
            logger.warning(
                "injection skipped: could not bring AVImark to the foreground"
            )
            self.last_result = "refused_not_foreground"
            return None
        return hwnd

    def focus_and_inject(self, text: str) -> bool:
        """Bring AVImark to the foreground ourselves, then paste into it.

        This is the path for the flyout / history "Copy & Inject" buttons: the
        vet clicks our window, so AVImark is *not* the foreground window and the
        plain ``inject`` guard would (correctly) refuse. Here we actively locate
        the AVImark window, raise it, and only paste once we've confirmed it's
        genuinely the foreground window -- so the note still can't land in the
        wrong application. Whatever field the caret was last in inside AVImark is
        where the paste goes; we can't target a specific field.
        """
        self.last_box_report = None
        hwnd = self._resolve_and_focus_target(text)
        if hwnd is None:
            return False
        if not self._copy_for_manual_paste(text):
            return False
        self._send_ctrl_v()
        logger.info(_CTRL_V_SENT)
        self.last_result = "single_block"
        return True

    # --- calibrated per-box injection ---------------------------------------
    #
    # We can't fill the four SOAP boxes by Tabbing between them -- unrelated
    # checkboxes sit in the keyboard order, so a blind Tab count lands in the wrong
    # field. Instead each box is targeted by its actual Win32 control, captured
    # once by `capture_calibration_box` and resolved back with `resolve_calibration_box`.
    # See avimark_calibration.py for the (pure) descriptor model and matching.

    def capture_calibration_box(self, screen_x: int, screen_y: int):
        """Identify the control under a calibration click as a ``BoxControl``.

        Called while the vet clicks inside one of AVImark's boxes during setup.
        Records the control's id/class and the click position relative to the
        top-level AVImark window, so it can be re-found later even after the window
        is recreated for a different patient.
        """
        # Per-monitor-v2 so the hit-test reads physical pixels on whichever monitor
        # the click is on; otherwise a System-aware thread virtualizes the point on
        # a non-primary-DPI monitor and WindowFromPoint lands on the wrong control.
        with dpi.physical_pixels():
            hwnd = win32gui.WindowFromPoint((screen_x, screen_y))
            control_id = win32gui.GetDlgCtrlID(hwnd)
            class_name = win32gui.GetClassName(hwnd)
            top = win32gui.GetAncestor(hwnd, _GA_ROOT)
            parent_rect = win32gui.GetWindowRect(top)
        descriptor = descriptor_from_capture(
            control_id, class_name, parent_rect, screen_x, screen_y
        )
        # Field diagnostic: if a calibration done on one monitor captures the same
        # control for every box, this line shows whether that monitor's DPI (and
        # our thread awareness) explains it -- see dpi.py and _enumerate_candidates.
        logger.info(
            "calibration capture at (%s, %s): control_id=%s class=%r rel=(%.3f, %.3f) [%s]",
            screen_x,
            screen_y,
            control_id,
            class_name,
            descriptor.rel_x,
            descriptor.rel_y,
            dpi.describe_point(screen_x, screen_y),
        )
        return descriptor

    def _enumerate_candidates(self, parent_hwnd):
        """List every child control of ``parent_hwnd`` with its id/class/rect."""
        results = []

        def _collect(hwnd, _extra):
            results.append(
                {
                    "hwnd": hwnd,
                    "control_id": win32gui.GetDlgCtrlID(hwnd),
                    "class_name": win32gui.GetClassName(hwnd),
                    "rect": win32gui.GetWindowRect(hwnd),
                }
            )
            return True

        win32gui.EnumChildWindows(parent_hwnd, _collect, None)
        # Diagnostic: the live control ids under the target window, so a bad resolve
        # shows whether the box's stored id is even present (id match) or the window
        # is the wrong one (forcing the position fallback that can collapse boxes).
        logger.info(
            "enumerated %d controls under window %s: control_ids=%s",
            len(results),
            parent_hwnd,
            sorted({r["control_id"] for r in results}),
        )
        return results

    def match_calibration_box(self, parent_hwnd, box):
        """Resolve a calibrated ``box`` to a live control under the window, as a
        ``ControlMatch`` (hwnd, how it matched, live class), or None."""
        # Same physical-pixel context as capture, so the child rects and the parent
        # rect are read in the one coordinate space the calibration was taken in.
        with dpi.physical_pixels():
            candidates = self._enumerate_candidates(parent_hwnd)
            parent_rect = win32gui.GetWindowRect(parent_hwnd)
        return match_control(candidates, box, parent_rect)

    def resolve_calibration_box(self, parent_hwnd, box):
        """Resolve a calibrated ``box`` back to a live control hwnd under the window."""
        match = self.match_calibration_box(parent_hwnd, box)
        return None if match is None else match.hwnd

    def _text_length(self, hwnd) -> int:
        return win32gui.SendMessage(hwnd, _WM_GETTEXTLENGTH, 0, 0)

    def _set_control_text(self, hwnd, text):
        """Paste ``text`` straight into one EDIT/RichEdit control.

        Puts ``text`` on the clipboard, selects the control's whole contents and
        sends it ``WM_PASTE`` -- both via ``SendMessage``, which marshals to the
        control's own thread and returns once the control has handled it. It must
        be a *paste*, not ``EM_REPLACESEL``: AVImark's Delphi data-aware boxes only
        write their text back to the record when it arrives as a user edit (their
        paste/keypress handlers put the record into edit mode); ``EM_REPLACESEL``
        only changed what the box showed, so pressing OK saved at most one box.
        Unlike a global Ctrl+V, this targets *this exact* hwnd, so there's no focus
        race and no dependence on the window being foreground.
        """
        self.copy_to_clipboard(text)
        win32gui.SendMessage(hwnd, _EM_SETSEL, 0, -1)
        win32gui.SendMessage(hwnd, _WM_PASTE, 0, 0)

    def _paste_calibrated(
        self, parent_hwnd, section_fields, calibration, clipboard_text=None
    ) -> bool:
        """Place each ``(section, text)`` straight into its calibrated box.

        Each box is pasted from the clipboard, so ``clipboard_text`` (the whole
        note) is put back on it afterwards, leaving the vet the same clipboard as
        the single-block paste rather than just the last section.

        Resolves *every* box first; if any can't be resolved (or isn't calibrated),
        or if two boxes resolve to the *same* control, it returns False without
        writing anything -- so the caller can fall back to a safe single-block paste
        rather than scatter a half-placed note or let one box overwrite another.
        """
        self.last_box_report = None
        # last_result survives between injects, and the callers read it to tell a
        # partial paste (don't fall back) from any other failure (do). Clear it here
        # so last inject's partial can't suppress this one's fallback.
        self.last_result = None
        self.last_missing_sections = []
        resolved = []
        seen = {}
        for section, text in section_fields:
            box = calibration.get(section)
            if box is None:
                logger.warning("calibrated paste aborted: no calibration for %r", section)
                return False
            match = self.match_calibration_box(parent_hwnd, box)
            hwnd = None if match is None else match.hwnd
            logger.info(
                "resolve %r: stored control_id=%s class=%r -> hwnd=%s",
                section,
                box.control_id,
                box.class_name,
                hwnd,
            )
            if hwnd is None:
                logger.warning("calibrated paste aborted: could not resolve %r box", section)
                return False
            if hwnd in seen:
                logger.warning(
                    "calibrated paste aborted: %r and %r resolved to the same control "
                    "(%s) -- stale calibration",
                    seen[hwnd],
                    section,
                    hwnd,
                )
                return False
            seen[hwnd] = section
            resolved.append((section, match, text))

        report = {}
        missing = []
        for section, match, text in resolved:
            # The control stores CRLF, so a multi-line section comes back one character
            # longer per break -- comparing against len(text) would read every
            # multi-line box as short.
            expected = len(to_crlf(text))
            chars_after = self._paste_into_box(section, match, text, expected)
            if chars_after != expected:
                missing.append(section)
            # Lengths only (never the text): shows whether each box took the paste.
            logger.info(
                "calibrated paste: %d chars into %r box (control %s, %s match, class %r), "
                "box now holds %s chars",
                len(text),
                section,
                match.hwnd,
                match.kind,
                match.class_name,
                chars_after,
            )
            report[section] = {
                "class": match.class_name,
                "match": match.kind,
                "chars_sent": len(text),
                "chars_after": chars_after,
            }
        self.last_box_report = report
        self.last_missing_sections = missing

        if missing and len(missing) < len(resolved):
            # Some boxes hold their section and some don't. The caller must *not* fall
            # back to the single-block paste: that would put the whole note into one
            # box on top of the ones that landed, which is a worse mess to unpick than
            # a missing section. A re-inject is idempotent (select-all then paste), so
            # clicking Inject again is the recovery.
            logger.warning(
                "calibrated paste incomplete: %s did not take the text; "
                "not falling back (the other boxes hold their sections)",
                ", ".join(missing),
            )
            self.last_result = "partial_per_box"
            return False
        if missing:
            logger.warning("calibrated paste failed: no box took its text")
            return False

        if clipboard_text is not None:
            try:
                self.copy_to_clipboard(clipboard_text)
            except _CLIPBOARD_ERROR:
                # The boxes are filled, which is what matters; the vet just doesn't get
                # the note back on their clipboard.
                logger.warning("could not restore the note to the clipboard")
        logger.info("SOAP note injected into AVImark across %d calibrated boxes", len(resolved))
        return True

    def _paste_into_box(self, section, match, text, expected) -> int:
        """Paste one section into its box, once more if the box didn't take it.

        Returns the box's length afterwards. ``WM_PASTE`` makes the *control* read the
        clipboard, so it has its own ``OpenClipboard`` call that we don't own and it
        reports nothing back -- a paste can fail silently even when our write
        succeeded. The box's own length is the only signal that it did.
        """
        chars_after = -1
        for attempt in range(_BOX_PASTE_ATTEMPTS):
            try:
                self._set_control_text(match.hwnd, text)
            except _CLIPBOARD_ERROR:
                logger.warning(
                    "clipboard held by another program while filling the %r box "
                    "(attempt %d of %d)",
                    section,
                    attempt + 1,
                    _BOX_PASTE_ATTEMPTS,
                )
                continue
            chars_after = self._text_length(match.hwnd)
            if chars_after == expected:
                return chars_after
            logger.warning(
                "the %r box took %s of %d characters (attempt %d of %d)",
                section,
                chars_after,
                expected,
                attempt + 1,
                _BOX_PASTE_ATTEMPTS,
            )
        return chars_after

    def inject_calibrated(self, section_fields, calibration, fallback_text: str) -> bool:
        """Calibrated counterpart of ``inject``, for the hotkey's automatic paste.

        Keeps ``inject``'s strict guard: AVImark must already be the foreground
        window, and nothing is raised or pasted otherwise. Places each section in
        its box in that window; if the boxes can't be resolved (stale
        calibration) it degrades to one block with Ctrl+V, which is safe because
        AVImark was just confirmed to be in front.
        """
        self.last_box_report = None
        if not self.is_avimark_foreground():
            logger.warning("calibrated injection skipped: AVImark is not the foreground window")
            self.last_result = "refused_not_foreground"
            return False
        parent_hwnd = win32gui.GetForegroundWindow()
        if self._paste_calibrated(parent_hwnd, section_fields, calibration):
            self.last_result = "per_box"
            return True
        if self.last_result == "partial_per_box":
            return False
        logger.info("calibrated paste unavailable; falling back to single-block paste")
        if not self._copy_for_manual_paste(fallback_text):
            return False
        self._send_ctrl_v()
        logger.info(_CTRL_V_SENT)
        self.last_result = "single_block_fallback"
        return True

    def focus_and_inject_fields_calibrated(
        self, section_fields, calibration, fallback_text: str
    ) -> bool:
        """Calibrated counterpart of ``focus_and_inject`` for the flyout/history.

        Resolves *which* AVImark chart to use (same safety + ambiguity refusal) and
        raises it so the vet sees it fill, then pastes each section into its box via
        SendMessage (``WM_PASTE``) -- which delivers straight to each control, so this path does
        **not** require the window to be the foreground one (that foreground gate was
        both the layout-4 "all boxes empty" failure and the intermittent real-world
        "could not bring AVImark to the foreground" skip). If the boxes can't be
        resolved (stale calibration), it degrades to a single-block paste; that
        fallback uses a global Ctrl+V, which *does* need AVImark foreground, so it
        refuses (leaving the note on the clipboard) if it isn't.
        """
        self.last_box_report = None
        hwnd = self._resolve_target(fallback_text)
        if hwnd is None:
            return False
        self._raise_window(hwnd)
        if self._paste_calibrated(
            hwnd, section_fields, calibration, clipboard_text=fallback_text
        ):
            self.last_result = "per_box"
            return True
        if self.last_result == "partial_per_box":
            return False
        logger.info("calibrated paste unavailable; falling back to single-block paste")
        if not self.is_avimark_foreground():
            logger.warning(
                "injection skipped: could not bring AVImark to the foreground for "
                "single-block fallback; note copied to clipboard for manual paste"
            )
            if self._copy_for_manual_paste(fallback_text):
                self.last_result = "refused_not_foreground"
            return False
        if not self._copy_for_manual_paste(fallback_text):
            return False
        self._send_ctrl_v()
        logger.info(_CTRL_V_SENT)
        self.last_result = "single_block_fallback"
        return True

    def _send_ctrl_v(self):
        win32api.keybd_event(win32con.VK_CONTROL, 0, 0, 0)
        win32api.keybd_event(ord("V"), 0, 0, 0)
        win32api.keybd_event(ord("V"), 0, win32con.KEYEVENTF_KEYUP, 0)
        win32api.keybd_event(win32con.VK_CONTROL, 0, win32con.KEYEVENTF_KEYUP, 0)
