"""The clipboard boundary: Windows line endings, and a clipboard another app may hold.

Windows EDIT controls (and the Delphi memo boxes built on them) break lines only on
CRLF, so a note joined with bare "\n" lands in AVImark as one run-on line. The app's
internal representation stays "\n" -- see ``pipeline.format_soap_text`` and its inverse
-- and the conversion happens here, at the edge, on the way to the clipboard.
"""

import pyperclip

from vet_soap_notetaker import clipboard


# --- to_crlf ---------------------------------------------------------------


def test_to_crlf_turns_a_bare_newline_into_a_windows_line_break():
    assert clipboard.to_crlf("one\ntwo") == "one\r\ntwo"


def test_to_crlf_leaves_text_that_already_has_windows_line_breaks_alone():
    # Idempotence matters: a note can reach the clipboard after a round trip
    # through the flyout's Tk text widget, so this may run on its own output.
    assert clipboard.to_crlf("one\r\ntwo") == "one\r\ntwo"
    assert clipboard.to_crlf(clipboard.to_crlf("one\ntwo")) == "one\r\ntwo"


def test_to_crlf_normalises_a_lone_carriage_return():
    assert clipboard.to_crlf("one\rtwo") == "one\r\ntwo"


def test_to_crlf_leaves_single_line_text_untouched():
    assert clipboard.to_crlf("SUBJECTIVE: BAR, eating well.") == "SUBJECTIVE: BAR, eating well."


def test_to_crlf_keeps_blank_lines_as_blank_lines():
    assert clipboard.to_crlf("one\n\ntwo") == "one\r\n\r\ntwo"


# --- copy ------------------------------------------------------------------


def test_copy_puts_windows_line_endings_on_the_clipboard(mocker):
    pyperclip_copy = mocker.patch("vet_soap_notetaker.clipboard.pyperclip.copy")

    assert clipboard.copy("one\ntwo") is True

    pyperclip_copy.assert_called_once_with("one\r\ntwo")


def test_copy_answers_false_when_another_app_is_holding_the_clipboard(mocker):
    # A wedged clipboard must not put a traceback through a Tk button callback:
    # the caller gets False and can say so on screen instead.
    mocker.patch(
        "vet_soap_notetaker.clipboard.pyperclip.copy",
        # PyperclipWindowsException (what Windows really raises) can't be constructed off
        # Windows -- its __init__ calls ctypes.WinError() -- and it subclasses this.
        side_effect=pyperclip.PyperclipException("access denied"),
    )

    assert clipboard.copy("one\ntwo") is False


def test_a_failed_copy_logs_the_failure_type_without_the_note(mocker, caplog):
    mocker.patch(
        "vet_soap_notetaker.clipboard.pyperclip.copy",
        # PyperclipWindowsException (what Windows really raises) can't be constructed off
        # Windows -- its __init__ calls ctypes.WinError() -- and it subclasses this.
        side_effect=pyperclip.PyperclipException("access denied"),
    )

    with caplog.at_level("WARNING"):
        clipboard.copy("SUBJECTIVE: Bella is vomiting.")

    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "PyperclipException" in logged
    assert "Bella" not in logged
    assert "vomiting" not in logged
