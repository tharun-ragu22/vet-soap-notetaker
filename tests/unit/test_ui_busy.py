"""The busy state around a blocking button action.

An inject can take a noticeable moment -- it cycles the clipboard through four boxes
and retries a clipboard another program is holding -- and with no feedback it looks
like nothing happened, so the vet clicks again. Clicking again mid-paste is itself a
cause of the contention, so the button has to say what it's doing and refuse clicks
until it's finished.
"""

import tkinter

import pytest

from vet_soap_notetaker import ui_busy


@pytest.fixture
def tk_root():
    root = tkinter.Tk()
    root.withdraw()
    yield root
    root.destroy()


def _button(root, text="Go"):
    return tkinter.Button(root, text=text)


def test_the_clicked_button_shows_the_label_and_refuses_clicks(tk_root):
    button = _button(tk_root, "Copy & Inject to AVImark")
    seen = {}

    with ui_busy.busy(tk_root, [button], active=button, label="Injecting…"):
        seen["text"] = button.cget("text")
        seen["state"] = str(button.cget("state"))

    assert seen == {"text": "Injecting…", "state": "disabled"}


def test_everything_is_restored_afterwards(tk_root):
    button = _button(tk_root, "Copy & Inject to AVImark")

    with ui_busy.busy(tk_root, [button], active=button, label="Injecting…"):
        pass

    assert button.cget("text") == "Copy & Inject to AVImark"
    assert str(button.cget("state")) == "normal"


def test_the_other_buttons_are_disabled_but_keep_their_text(tk_root):
    # The Copy button writes the clipboard too, so a click mid-inject would contend
    # for the very resource the paste loop is cycling through.
    clicked = _button(tk_root, "Copy & Inject to AVImark")
    other = _button(tk_root, "Copy SOAP Note")
    seen = {}

    with ui_busy.busy(tk_root, [clicked, other], active=clicked, label="Injecting…"):
        seen["text"] = other.cget("text")
        seen["state"] = str(other.cget("state"))

    assert seen == {"text": "Copy SOAP Note", "state": "disabled"}
    assert str(other.cget("state")) == "normal"


def test_a_button_that_was_already_disabled_stays_disabled(tk_root):
    # Save Changes is disabled until there are edits; the busy state must not switch
    # it on afterwards.
    already = _button(tk_root)
    already.config(state="disabled")

    with ui_busy.busy(tk_root, [already]):
        pass

    assert str(already.cget("state")) == "disabled"


def test_an_action_that_raises_still_restores_the_buttons(tk_root):
    button = _button(tk_root, "Copy & Inject to AVImark")

    with pytest.raises(RuntimeError):
        with ui_busy.busy(tk_root, [button], active=button, label="Injecting…"):
            raise RuntimeError("inject blew up")

    assert button.cget("text") == "Copy & Inject to AVImark"
    assert str(button.cget("state")) == "normal"


def test_an_action_that_destroys_the_window_does_not_raise(tk_root):
    # What the flyout really does: it injects and then destroys itself, so the
    # widgets are gone by the time we restore them.
    window = tkinter.Toplevel(tk_root)
    button = _button(window)

    with ui_busy.busy(tk_root, [button], active=button, label="Injecting…"):
        window.destroy()


def test_no_active_button_means_nothing_is_relabelled(tk_root):
    button = _button(tk_root, "Delete")

    with ui_busy.busy(tk_root, [button]):
        assert button.cget("text") == "Delete"
        assert str(button.cget("state")) == "disabled"


def test_none_in_the_button_list_is_ignored(tk_root):
    # The flyout's buttons are None on a message-only flyout, and History's vary by
    # appointment stage, so callers pass whatever they have.
    button = _button(tk_root)

    with ui_busy.busy(tk_root, [button, None], active=button, label="Injecting…"):
        assert str(button.cget("state")) == "disabled"

    assert str(button.cget("state")) == "normal"
