"""The clipboard boundary: Windows line endings, on the way out.

Windows EDIT controls -- and the Delphi memo boxes AVImark builds on them -- treat only
CRLF as a line break. A bare "\n" is a character they render as nothing, so a note
joined with "\n" arrives in the chart as one run-on line and the whole one-idea-per-line
style is lost at the last step.

The app's internal representation stays "\n": ``pipeline.format_soap_text()`` and its
inverse ``parse_soap_text()`` are a matched pair, and the regex that splits a note back
into sections depends on it. So the conversion belongs here, at the edge, on the way to
the clipboard -- and nothing in the app reads the clipboard back, so normalising on write
is safe.
"""

import logging

import pyperclip

logger = logging.getLogger("vet_soap_notetaker.clipboard")


def to_crlf(text: str) -> str:
    """Give ``text`` Windows line endings, whatever it arrives with.

    Idempotent by construction: it flattens everything to "\n" first, so text that
    already carries CRLF never becomes "\r\r\n". That matters because a note can reach
    the clipboard after a round trip through the flyout's Tk text widget.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")


def copy(text: str) -> bool:
    """Put ``text`` on the clipboard for a manual paste. Returns whether it landed.

    Answers False rather than raising when the clipboard can't be opened: only one
    process may hold the Windows clipboard at a time, there's no way to wait for it and
    no OS timeout, so a hung application can hold it indefinitely. That's a real
    condition the vet can be told about, not a crash to put through a Tk callback.
    """
    try:
        pyperclip.copy(to_crlf(text))
    except pyperclip.PyperclipException as exc:
        # Type only, never the note: this goes to the log file and is forwarded as a
        # diagnostic_log event.
        logger.warning("could not put the note on the clipboard: %s", type(exc).__name__)
        return False
    return True
