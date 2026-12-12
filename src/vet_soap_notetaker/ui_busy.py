"""A busy state for a button whose action blocks the Tk loop.

Injecting a note is a short blocking call -- it cycles the clipboard through the four
calibrated boxes, retrying one another program is holding -- and with no feedback it
looks like nothing happened, so the vet clicks again. A second click mid-paste is
itself a cause of that contention, so the button has to say what it's doing and refuse
clicks until it's done.

Deliberately synchronous: the action keeps running on the Tk main thread, so "until
it's done" is exact (the button comes back when the call returns, not when a worker
thread happens to report in) and no Win32 focus call moves off the main thread. The
cost is a frozen window for the duration, which is bounded and usually imperceptible.
"""

import contextlib
import logging
import tkinter as tk

logger = logging.getLogger("vet_soap_notetaker.ui_busy")


@contextlib.contextmanager
def busy(root, buttons, active=None, label=None):
    """Disable ``buttons`` for the duration, showing ``label`` on ``active``.

    ``buttons`` may contain None (the flyout's buttons are None when it's showing a
    message, and History's vary by appointment stage). A button that was already
    disabled stays disabled afterwards -- History's Save is off until there are edits,
    and the busy state must not switch it on.
    """
    restore = []
    for button in buttons:
        if button is None:
            continue
        restore.append((button, _get(button, "state"), _get(button, "text")))
        _set(button, state="disabled")
    if active is not None and label is not None:
        _set(active, text=label)
    # Paint the change before the blocking call starts, or the vet never sees it.
    _update(root)
    try:
        yield
    finally:
        for button, state, text in restore:
            _set(button, state=state, text=text)


def _get(widget, option):
    try:
        return widget.cget(option)
    except tk.TclError:
        return None


def _set(widget, **options):
    # The widget may be gone: the flyout injects and then destroys itself, so the
    # restore runs against a dead window.
    try:
        widget.config(**{k: v for k, v in options.items() if v is not None})
    except tk.TclError:
        pass


def _update(root):
    try:
        root.update_idletasks()
    except tk.TclError:
        pass
