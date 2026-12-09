"""Tests for the calibrated (per-box) injection path on AvimarkInjector.

The pure matching is covered in test_avimark_calibration.py; here we pin the Win32
glue -- capturing a control under the cursor, enumerating a window's children,
focusing a specific control cross-thread, and pasting each SOAP section into its
own box -- by patching the win32* modules, the same way the rest of the injector
tests do.
"""

import pytest

from vet_soap_notetaker.avimark_calibration import (
    SOAP_SECTIONS,
    BoxCalibration,
    BoxControl,
    ControlMatch,
)
from vet_soap_notetaker.avimark_injector import AvimarkInjector


def _full_calibration():
    return BoxCalibration(
        boxes={
            section: BoxControl(control_id=1000 + i, class_name="Edit", rel_x=0.1, rel_y=0.1 * i)
            for i, section in enumerate(SOAP_SECTIONS)
        }
    )


def _fields(**overrides):
    base = {
        "subjective": "S text",
        "objective": "O text",
        "assessment": "A text",
        "plan": "P text",
    }
    base.update(overrides)
    return [(section, base[section]) for section in SOAP_SECTIONS]


# --- capture -----------------------------------------------------------------


def test_capture_calibration_box_builds_descriptor_from_the_click(mocker):
    win32gui = mocker.patch("vet_soap_notetaker.avimark_injector.win32gui")
    win32gui.WindowFromPoint.return_value = 500
    win32gui.GetDlgCtrlID.return_value = 1007
    win32gui.GetClassName.return_value = "RichEdit20W"
    win32gui.GetAncestor.return_value = 100  # top-level AVImark window
    win32gui.GetWindowRect.return_value = (0, 0, 400, 400)

    injector = AvimarkInjector()
    box = injector.capture_calibration_box(100, 200)

    win32gui.WindowFromPoint.assert_called_once_with((100, 200))
    assert box.control_id == 1007
    assert box.class_name == "RichEdit20W"
    assert box.rel_x == pytest.approx(0.25)  # 100 / 400
    assert box.rel_y == pytest.approx(0.5)  # 200 / 400


def test_capture_calibration_box_runs_under_per_monitor_dpi(mocker):
    # The hit-test must read true physical pixels regardless of which monitor the
    # click is on, so WindowFromPoint can't be virtualized onto the wrong control.
    win32gui = mocker.patch("vet_soap_notetaker.avimark_injector.win32gui")
    win32gui.WindowFromPoint.return_value = 500
    win32gui.GetDlgCtrlID.return_value = 1007
    win32gui.GetClassName.return_value = "Edit"
    win32gui.GetAncestor.return_value = 100
    win32gui.GetWindowRect.return_value = (0, 0, 400, 400)
    cm = mocker.patch("vet_soap_notetaker.avimark_injector.dpi.physical_pixels")

    AvimarkInjector().capture_calibration_box(100, 200)

    cm.assert_called_once_with()
    cm.return_value.__enter__.assert_called_once()
    cm.return_value.__exit__.assert_called_once()


def test_resolve_calibration_box_runs_under_per_monitor_dpi(mocker):
    win32gui = mocker.patch("vet_soap_notetaker.avimark_injector.win32gui")
    _fake_enum(win32gui, {10: (1002, "Edit", (0, 200, 100, 300))})
    cm = mocker.patch("vet_soap_notetaker.avimark_injector.dpi.physical_pixels")
    box = BoxControl(control_id=1002, class_name="Edit", rel_x=0.0, rel_y=0.0)

    AvimarkInjector().resolve_calibration_box(999, box)

    cm.assert_called_once_with()
    cm.return_value.__enter__.assert_called_once()
    cm.return_value.__exit__.assert_called_once()


# --- resolve -----------------------------------------------------------------


def _fake_enum(win32gui, children):
    """Wire the patched win32gui so EnumChildWindows + getters describe `children`.

    `children` maps hwnd -> (control_id, class_name, rect).
    """

    def enum(parent, callback, extra):
        for hwnd in children:
            callback(hwnd, extra)

    win32gui.EnumChildWindows.side_effect = enum
    win32gui.GetDlgCtrlID.side_effect = lambda h: children[h][0]
    win32gui.GetClassName.side_effect = lambda h: children[h][1]

    rects = {h: children[h][2] for h in children}
    rects[999] = (0, 0, 1000, 1000)  # the parent window's rect

    win32gui.GetWindowRect.side_effect = lambda h: rects[h]


def test_resolve_calibration_box_matches_the_enumerated_child_by_id(mocker):
    win32gui = mocker.patch("vet_soap_notetaker.avimark_injector.win32gui")
    _fake_enum(
        win32gui,
        {
            10: (1000, "Edit", (0, 0, 100, 100)),
            20: (1002, "Edit", (0, 200, 100, 300)),  # the one we want
            30: (1003, "Edit", (0, 400, 100, 500)),
        },
    )
    box = BoxControl(control_id=1002, class_name="Edit", rel_x=0.0, rel_y=0.0)

    injector = AvimarkInjector()
    assert injector.resolve_calibration_box(999, box) == 20


def test_resolve_calibration_box_returns_none_when_no_children(mocker):
    win32gui = mocker.patch("vet_soap_notetaker.avimark_injector.win32gui")
    _fake_enum(win32gui, {})
    box = BoxControl(control_id=1002, class_name="Edit", rel_x=0.0, rel_y=0.0)

    injector = AvimarkInjector()
    assert injector.resolve_calibration_box(999, box) is None


# --- set a control's text as a paste (no focus / keystroke) ------------------


def test_set_control_text_pastes_into_that_exact_control(mocker):
    win32gui = mocker.patch("vet_soap_notetaker.avimark_injector.win32gui")
    from vet_soap_notetaker import avimark_injector as mod

    injector = AvimarkInjector()
    events = []
    mocker.patch.object(
        injector, "copy_to_clipboard", side_effect=lambda text: events.append(("clip", text))
    )
    win32gui.SendMessage.side_effect = lambda *args: events.append(args)

    injector._set_control_text(555, "hello")

    # The section goes on the clipboard, then the whole box is selected and sent a
    # WM_PASTE. AVImark's Delphi data-aware boxes only save text they see as a user
    # edit (typing/paste puts the record into edit mode); EM_REPLACESEL only changed
    # what the box showed, so OK dropped it. SendMessage still targets *this exact*
    # hwnd synchronously: no focus race, no foreground dependence.
    assert events[:3] == [
        ("clip", "hello"),
        (555, mod._EM_SETSEL, 0, -1),
        (555, mod._WM_PASTE, 0, 0),
    ]
    assert all(e[1] != mod._EM_REPLACESEL for e in events if e[0] == 555)


# --- _paste_calibrated -------------------------------------------------------


def test_paste_calibrated_sets_each_box_text_in_order(mocker):
    mocker.patch("vet_soap_notetaker.avimark_injector.win32gui")
    injector = AvimarkInjector()
    hwnds = {"subjective": 1, "objective": 2, "assessment": 3, "plan": 4}
    mocker.patch.object(
        injector,
        "match_calibration_box",
        side_effect=_as_match(lambda parent, box: _hwnd_for(box, hwnds)),
    )
    setter = mocker.patch.object(injector, "_set_control_text")
    mocker.patch.object(injector, "_text_length", side_effect=_took_the_paste())

    ok = injector._paste_calibrated(999, _fields(), _full_calibration())

    assert ok is True
    # each section's text set straight into its own resolved control, in SOAP order
    assert setter.call_args_list == [
        mocker.call(1, "S text"),
        mocker.call(2, "O text"),
        mocker.call(3, "A text"),
        mocker.call(4, "P text"),
    ]


def test_paste_calibrated_leaves_the_whole_note_on_the_clipboard(mocker):
    mocker.patch("vet_soap_notetaker.avimark_injector.win32gui")
    # Each box is pasted from the clipboard, so without this the vet would be left
    # holding just the Plan text; restore the full note like the single-block path.
    injector = AvimarkInjector()
    hwnds = {"subjective": 1, "objective": 2, "assessment": 3, "plan": 4}
    mocker.patch.object(
        injector,
        "match_calibration_box",
        side_effect=_as_match(lambda parent, box: _hwnd_for(box, hwnds)),
    )
    calls = []
    mocker.patch.object(injector, "_set_control_text", side_effect=lambda h, t: calls.append("set"))
    clip = mocker.patch.object(
        injector, "copy_to_clipboard", side_effect=lambda t: calls.append(("clip", t))
    )
    mocker.patch.object(injector, "_text_length", side_effect=_took_the_paste())

    ok = injector._paste_calibrated(999, _fields(), _full_calibration(), clipboard_text="FULL NOTE")

    assert ok is True
    assert calls[-1] == ("clip", "FULL NOTE")
    clip.assert_called_once_with("FULL NOTE")


def test_focus_and_inject_calibrated_restores_the_full_note_to_the_clipboard(mocker):
    injector = AvimarkInjector()
    mocker.patch.object(injector, "_resolve_target", return_value=999)
    mocker.patch.object(injector, "_raise_window")
    paste = mocker.patch.object(injector, "_paste_calibrated", return_value=True)

    injector.focus_and_inject_fields_calibrated(_fields(), _full_calibration(), "the blob")

    assert paste.call_args.kwargs["clipboard_text"] == "the blob"


def test_paste_calibrated_sets_distinct_controls_for_distinct_boxes(mocker):
    # Regression guard for the "S/O/A filled but Plan empty" bug: each box must get
    # its own control. If two boxes resolve to the same hwnd we must abort rather
    # than let one box's text overwrite/append into another's.
    injector = AvimarkInjector()

    def resolve(parent, box):
        # plan collides onto the assessment control
        return 3 if box.control_id in (1002, 1003) else {1000: 1, 1001: 2}[box.control_id]

    mocker.patch.object(injector, "match_calibration_box", side_effect=_as_match(resolve))
    setter = mocker.patch.object(injector, "_set_control_text")

    ok = injector._paste_calibrated(999, _fields(), _full_calibration())

    assert ok is False
    setter.assert_not_called()


def test_paste_calibrated_bails_without_pasting_if_a_box_is_unresolved(mocker):
    injector = AvimarkInjector()

    def resolve(parent, box):
        # fail to resolve the assessment box; the others resolve to distinct hwnds
        return None if box.control_id == 1002 else 40 + box.control_id

    mocker.patch.object(injector, "match_calibration_box", side_effect=_as_match(resolve))
    setter = mocker.patch.object(injector, "_set_control_text")

    ok = injector._paste_calibrated(999, _fields(), _full_calibration())

    assert ok is False
    # nothing set -- we resolve everything first, then paste, so a miss aborts cleanly
    setter.assert_not_called()


def _as_match(resolve, kind="id", class_name="Edit"):
    # Wrap an hwnd-returning fake resolver as a match_calibration_box fake.
    def match(parent, box):
        hwnd = resolve(parent, box)
        return None if hwnd is None else ControlMatch(hwnd, kind, class_name)

    return match


def test_match_calibration_box_reports_the_live_control_and_how_it_matched(mocker):
    win32gui = mocker.patch("vet_soap_notetaker.avimark_injector.win32gui")
    _fake_enum(win32gui, {20: (1002, "TDBRichEdit", (0, 200, 100, 300))})
    box = BoxControl(control_id=1002, class_name="Edit", rel_x=0.0, rel_y=0.0)

    match = AvimarkInjector().match_calibration_box(999, box)

    assert match == ControlMatch(20, "id", "TDBRichEdit")


def test_paste_calibrated_reports_each_box_without_its_text(mocker):
    injector = AvimarkInjector()
    hwnds = {"subjective": 1, "objective": 2, "assessment": 3, "plan": 4}
    mocker.patch.object(
        injector,
        "match_calibration_box",
        side_effect=_as_match(lambda parent, box: _hwnd_for(box, hwnds), "position", "TDBMemo"),
    )
    mocker.patch.object(injector, "_set_control_text")
    mocker.patch.object(injector, "_text_length", side_effect=lambda hwnd: hwnd * 100)

    injector._paste_calibrated(999, _fields(plan="Plan text!"), _full_calibration())

    assert injector.last_box_report == {
        "subjective": {"class": "TDBMemo", "match": "position", "chars_sent": 6, "chars_after": 100},
        "objective": {"class": "TDBMemo", "match": "position", "chars_sent": 6, "chars_after": 200},
        "assessment": {"class": "TDBMemo", "match": "position", "chars_sent": 6, "chars_after": 300},
        "plan": {"class": "TDBMemo", "match": "position", "chars_sent": 10, "chars_after": 400},
    }


def test_an_aborted_calibrated_paste_leaves_no_box_report(mocker):
    injector = AvimarkInjector()
    injector.last_box_report = {"stale": {}}
    mocker.patch.object(injector, "match_calibration_box", return_value=None)

    injector._paste_calibrated(999, _fields(), _full_calibration())

    assert injector.last_box_report is None


def test_a_single_block_inject_clears_an_earlier_box_report(mocker):
    mocker.patch.object(AvimarkInjector, "is_avimark_foreground", return_value=True)
    mocker.patch.object(AvimarkInjector, "copy_to_clipboard")
    mocker.patch.object(AvimarkInjector, "_send_ctrl_v")
    injector = AvimarkInjector()
    injector.last_box_report = {"stale": {}}

    injector.inject("note")

    assert injector.last_box_report is None


def _hwnd_for(box, hwnds):
    # map the calibration BoxControl back to its section via control_id
    for i, section in enumerate(SOAP_SECTIONS):
        if box.control_id == 1000 + i:
            return hwnds[section]
    return None


# --- inject_calibrated (the hotkey's automatic paste) --------------------------


def test_inject_calibrated_refuses_when_avimark_not_foreground(mocker):
    # Same strict guard as inject(): the automatic path never raises a window or
    # pastes anywhere unless AVImark is already the foreground window.
    injector = AvimarkInjector()
    mocker.patch.object(injector, "is_avimark_foreground", return_value=False)
    paste = mocker.patch.object(injector, "_paste_calibrated")
    raise_window = mocker.patch.object(injector, "_raise_window")
    ctrl_v = mocker.patch.object(injector, "_send_ctrl_v")

    assert injector.inject_calibrated(_fields(), _full_calibration(), "blob") is False
    paste.assert_not_called()
    raise_window.assert_not_called()
    ctrl_v.assert_not_called()
    assert injector.last_result == "refused_not_foreground"


def test_inject_calibrated_pastes_per_box_into_the_foreground_window(mocker):
    win32gui = mocker.patch("vet_soap_notetaker.avimark_injector.win32gui")
    win32gui.GetForegroundWindow.return_value = 321
    injector = AvimarkInjector()
    mocker.patch.object(injector, "is_avimark_foreground", return_value=True)
    paste = mocker.patch.object(injector, "_paste_calibrated", return_value=True)
    ctrl_v = mocker.patch.object(injector, "_send_ctrl_v")

    assert injector.inject_calibrated(_fields(), _full_calibration(), "blob") is True
    assert paste.call_args.args[0] == 321  # parent = foreground window
    assert paste.call_args.args[1] == _fields()
    ctrl_v.assert_not_called()
    assert injector.last_result == "per_box"


def test_inject_calibrated_falls_back_to_one_block_when_a_box_cant_be_resolved(mocker):
    mocker.patch("vet_soap_notetaker.avimark_injector.win32gui")
    injector = AvimarkInjector()
    mocker.patch.object(injector, "is_avimark_foreground", return_value=True)
    mocker.patch.object(injector, "_paste_calibrated", return_value=False)
    copy = mocker.patch.object(injector, "copy_to_clipboard")
    ctrl_v = mocker.patch.object(injector, "_send_ctrl_v")

    assert injector.inject_calibrated(_fields(), _full_calibration(), "the blob") is True
    copy.assert_called_once_with("the blob")
    ctrl_v.assert_called_once()
    assert injector.last_result == "single_block_fallback"


def test_a_ctrl_v_paste_is_not_logged_as_a_confirmed_inject(mocker, caplog):
    # A global Ctrl+V can't tell whether any box took the text, so the log must
    # not claim the note landed (it did once, with nothing pasted).
    injector = AvimarkInjector()
    mocker.patch.object(injector, "is_avimark_foreground", return_value=True)
    mocker.patch.object(injector, "copy_to_clipboard")
    mocker.patch.object(injector, "_send_ctrl_v")

    with caplog.at_level("INFO", logger="vet_soap_notetaker.avimark_injector"):
        injector.inject("note")

    assert "Ctrl+V sent to AVImark" in caplog.text
    assert "injected into AVImark" not in caplog.text


# --- focus_and_inject_fields_calibrated --------------------------------------


def test_focus_and_inject_fields_calibrated_refuses_when_no_target(mocker):
    injector = AvimarkInjector()
    mocker.patch.object(injector, "_resolve_target", return_value=None)
    paste = mocker.patch.object(injector, "_paste_calibrated")

    ok = injector.focus_and_inject_fields_calibrated(_fields(), _full_calibration(), "blob")

    assert ok is False
    paste.assert_not_called()


def test_focus_and_inject_fields_calibrated_pastes_per_box_without_requiring_foreground(mocker):
    # The per-box paste uses SendMessage straight to each control, so it must NOT
    # bail just because the window couldn't be brought to the foreground -- that was
    # the "all four boxes empty" layout-4 regression.
    injector = AvimarkInjector()
    mocker.patch.object(injector, "_resolve_target", return_value=42)
    raise_window = mocker.patch.object(injector, "_raise_window")
    mocker.patch.object(injector, "_paste_calibrated", return_value=True)
    mocker.patch.object(injector, "is_avimark_foreground", return_value=False)
    copy = mocker.patch.object(injector, "copy_to_clipboard")
    ctrl_v = mocker.patch.object(injector, "_send_ctrl_v")

    ok = injector.focus_and_inject_fields_calibrated(_fields(), _full_calibration(), "blob")

    assert ok is True
    raise_window.assert_called_once_with(42)  # still raise it so the vet sees it fill
    # no single-blob fallback when per-box succeeded
    copy.assert_not_called()
    ctrl_v.assert_not_called()


def test_focus_and_inject_fields_calibrated_falls_back_to_single_blob_when_foreground(mocker):
    injector = AvimarkInjector()
    mocker.patch.object(injector, "_resolve_target", return_value=42)
    mocker.patch.object(injector, "_raise_window")
    mocker.patch.object(injector, "_paste_calibrated", return_value=False)
    mocker.patch.object(injector, "is_avimark_foreground", return_value=True)
    copy = mocker.patch.object(injector, "copy_to_clipboard")
    ctrl_v = mocker.patch.object(injector, "_send_ctrl_v")

    ok = injector.focus_and_inject_fields_calibrated(_fields(), _full_calibration(), "the blob")

    # still reports success: the note landed, just as one block in the focused box
    assert ok is True
    copy.assert_called_once_with("the blob")
    ctrl_v.assert_called_once()


def test_focus_and_inject_fields_calibrated_fallback_refuses_when_not_foreground(mocker):
    # The single-block fallback uses a global Ctrl+V, which DOES need AVImark
    # foreground; if it isn't, refuse rather than paste into the wrong app (the note
    # is left on the clipboard for a manual paste).
    injector = AvimarkInjector()
    mocker.patch.object(injector, "_resolve_target", return_value=42)
    mocker.patch.object(injector, "_raise_window")
    mocker.patch.object(injector, "_paste_calibrated", return_value=False)
    mocker.patch.object(injector, "is_avimark_foreground", return_value=False)
    ctrl_v = mocker.patch.object(injector, "_send_ctrl_v")
    copy = mocker.patch.object(injector, "copy_to_clipboard")

    ok = injector.focus_and_inject_fields_calibrated(_fields(), _full_calibration(), "the blob")

    assert ok is False
    ctrl_v.assert_not_called()
    # note is left on the clipboard so the vet can paste it manually
    copy.assert_called_once_with("the blob")


# --- last_result for the calibrated path -------------------------------------


def _calibrated(mocker, pasted, foreground=True, target=111):
    mocker.patch("vet_soap_notetaker.avimark_injector.win32gui")
    mocker.patch.object(AvimarkInjector, "_remembered_target", return_value=target)
    mocker.patch.object(AvimarkInjector, "find_avimark_windows", return_value=[])
    mocker.patch.object(AvimarkInjector, "_raise_window")
    mocker.patch.object(AvimarkInjector, "_paste_calibrated", return_value=pasted)
    mocker.patch.object(AvimarkInjector, "is_avimark_foreground", return_value=foreground)
    mocker.patch.object(AvimarkInjector, "copy_to_clipboard")
    mocker.patch.object(AvimarkInjector, "_send_ctrl_v")


@pytest.mark.parametrize(
    "pasted, foreground, target, expected",
    [
        (True, True, 111, "per_box"),
        (False, True, 111, "single_block_fallback"),
        (False, False, 111, "refused_not_foreground"),
        (True, True, None, "refused_no_window"),
    ],
)
def test_last_result_for_the_calibrated_inject(mocker, pasted, foreground, target, expected):
    _calibrated(mocker, pasted, foreground, target)
    injector = AvimarkInjector()

    injector.focus_and_inject_fields_calibrated(_fields(), _full_calibration(), "note")

    assert injector.last_result == expected


# --- verifying the paste, and what a partial one must not do ------------------


def _took_the_paste(length=6):
    """``_text_length`` side effect for a control that accepted the whole paste."""
    return lambda hwnd: length


def _clipboard_busy():
    from vet_soap_notetaker import avimark_injector

    return avimark_injector._CLIPBOARD_ERROR("access denied")


def _resolving(mocker, injector, hwnds=None):
    hwnds = hwnds or {"subjective": 1, "objective": 2, "assessment": 3, "plan": 4}
    mocker.patch.object(
        injector,
        "match_calibration_box",
        side_effect=_as_match(lambda parent, box: _hwnd_for(box, hwnds)),
    )


def test_paste_calibrated_counts_the_windows_line_breaks_it_sent(mocker):
    # The control stores CRLF, so a two-line section comes back one character longer
    # per break. Comparing against len(text) would read every multi-line box as short.
    injector = AvimarkInjector()
    _resolving(mocker, injector)
    mocker.patch.object(injector, "_set_control_text")
    mocker.patch.object(injector, "_text_length", side_effect=_took_the_paste(length=9))

    ok = injector._paste_calibrated(
        999, _fields(subjective="a\nb", objective="a\nb", assessment="a\nb", plan="a\nb"), _full_calibration()
    )

    # "a\r\nb" is 4 characters, not 3 -- 9 would be wrong for either, so assert the
    # boxes were judged short and the paste did not claim success.
    assert ok is False


def test_paste_calibrated_retries_a_box_that_did_not_take_the_paste(mocker):
    # WM_PASTE makes the *control* read the clipboard, so it can silently fail even
    # when our own write succeeded -- and it reports nothing back. The box's length
    # is the only signal.
    injector = AvimarkInjector()
    _resolving(mocker, injector)
    setter = mocker.patch.object(injector, "_set_control_text")
    lengths = {1: [6], 2: [0, 6], 3: [6], 4: [6]}
    mocker.patch.object(injector, "_text_length", side_effect=lambda hwnd: lengths[hwnd].pop(0))

    ok = injector._paste_calibrated(999, _fields(), _full_calibration())

    assert ok is True
    assert setter.call_args_list.count(mocker.call(2, "O text")) == 2


def test_a_box_that_never_takes_the_text_is_reported_as_a_partial(mocker):
    injector = AvimarkInjector()
    _resolving(mocker, injector)
    setter = mocker.patch.object(injector, "_set_control_text")
    mocker.patch.object(injector, "_text_length", side_effect=lambda hwnd: 0 if hwnd == 3 else 6)

    ok = injector._paste_calibrated(999, _fields(), _full_calibration())

    assert ok is False
    assert injector.last_result == "partial_per_box"
    assert injector.last_missing_sections == ["assessment"]
    # The later boxes are still attempted -- a lock held for one box has very likely
    # cleared by the next, and stopping throws away a box that would have worked.
    assert mocker.call(4, "P text") in setter.call_args_list


def test_a_clipboard_failure_on_one_box_still_tries_the_rest(mocker):
    injector = AvimarkInjector()
    _resolving(mocker, injector)

    def set_text(hwnd, text):
        if hwnd == 3:
            raise _clipboard_busy()

    setter = mocker.patch.object(injector, "_set_control_text", side_effect=set_text)
    mocker.patch.object(injector, "_text_length", side_effect=_took_the_paste())

    ok = injector._paste_calibrated(999, _fields(), _full_calibration())

    assert ok is False
    assert injector.last_result == "partial_per_box"
    assert injector.last_missing_sections == ["assessment"]
    assert mocker.call(4, "P text") in setter.call_args_list


def test_no_box_taking_the_text_is_not_a_partial(mocker):
    # Nothing was written, so the caller is free to fall back to a single block.
    injector = AvimarkInjector()
    _resolving(mocker, injector)
    mocker.patch.object(injector, "_set_control_text", side_effect=_clipboard_busy())
    mocker.patch.object(injector, "_text_length", side_effect=_took_the_paste())

    ok = injector._paste_calibrated(999, _fields(), _full_calibration())

    assert ok is False
    assert injector.last_result != "partial_per_box"
    assert injector.last_missing_sections == list(SOAP_SECTIONS)


def test_a_partial_paste_never_falls_back_to_a_single_block(mocker):
    # The single-block fallback pastes the *whole* note into one box. On top of boxes
    # that already hold their sections that's a worse mess than a missing section, so
    # a partial must stop here.
    mocker.patch("vet_soap_notetaker.avimark_injector.win32gui")
    mocker.patch.object(AvimarkInjector, "_remembered_target", return_value=111)
    mocker.patch.object(AvimarkInjector, "_raise_window")
    mocker.patch.object(AvimarkInjector, "is_avimark_foreground", return_value=True)
    copy = mocker.patch.object(AvimarkInjector, "copy_to_clipboard")
    ctrl_v = mocker.patch.object(AvimarkInjector, "_send_ctrl_v")

    injector = AvimarkInjector()

    def partial(*args, **kwargs):
        injector.last_result = "partial_per_box"
        injector.last_missing_sections = ["plan"]
        return False

    mocker.patch.object(injector, "_paste_calibrated", side_effect=partial)

    injected = injector.focus_and_inject_fields_calibrated(
        _fields(), _full_calibration(), "the whole note"
    )

    assert injected is False
    ctrl_v.assert_not_called()
    assert injector.last_result == "partial_per_box"
    copy.assert_not_called()


def test_a_dead_clipboard_on_the_fallback_path_refuses_instead_of_raising(mocker):
    # The single-block fallback starts by copying the note, so if the clipboard is
    # what failed it lands straight back on it. Refuse cleanly: the caller shows the
    # safety flyout, which has the note on screen.
    mocker.patch("vet_soap_notetaker.avimark_injector.win32gui")
    mocker.patch.object(AvimarkInjector, "_remembered_target", return_value=111)
    mocker.patch.object(AvimarkInjector, "_raise_window")
    mocker.patch.object(AvimarkInjector, "is_avimark_foreground", return_value=True)
    mocker.patch.object(AvimarkInjector, "_paste_calibrated", return_value=False)
    mocker.patch.object(AvimarkInjector, "copy_to_clipboard", side_effect=_clipboard_busy())
    ctrl_v = mocker.patch.object(AvimarkInjector, "_send_ctrl_v")

    injector = AvimarkInjector()
    injected = injector.focus_and_inject_fields_calibrated(
        _fields(), _full_calibration(), "the whole note"
    )

    assert injected is False
    assert injector.last_result == "refused_clipboard"
    ctrl_v.assert_not_called()


def test_a_stale_partial_does_not_suppress_the_next_inject_s_fallback(mocker):
    # last_result survives between injects, so a partial one must not make the *next*
    # inject (which failed for an unrelated reason, e.g. a stale calibration) skip
    # the single-block fallback it should have had.
    injector = AvimarkInjector()
    injector.last_result = "partial_per_box"
    mocker.patch.object(injector, "match_calibration_box", return_value=None)

    ok = injector._paste_calibrated(999, _fields(), _full_calibration())

    assert ok is False
    assert injector.last_result != "partial_per_box"
