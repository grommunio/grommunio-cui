# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Modal dialogs: confirmation, login, list picker, busy indicator."""
import syslog
import time
from typing import Callable, List, Optional

import urwid

from cui import util
from cui.ui import theme, widgets

_ = util.init_localization()


class Dialog:
    """Base of all modal dialogs. Subclasses set self.widget."""

    width = 56
    height = "pack"  # type: object
    closable = True

    def __init__(self, app):
        self.app = app
        self.widget = None  # type: Optional[urwid.Widget]

    def close(self) -> None:
        self.app.close_modal(self)

    def cancel(self) -> None:
        """Called when the user presses Esc."""
        if self.closable:
            self.close()

    def hints(self) -> list:
        return [("Enter", _("Confirm")), ("Esc", _("Cancel"))]


class Message(Dialog):
    """Plain message with a single button."""

    def __init__(self, app, title: str, text, on_close: Optional[Callable] = None):
        super().__init__(app)
        self._on_close = on_close
        body = widgets.TabPile([
            widgets.line(text),
            urwid.Divider(),
            widgets.buttons(widgets.Button(_("OK"), self.cancel, "primary")),
        ])
        body.focus_position = 2
        self.widget = widgets.framed(body, title)

    def cancel(self) -> None:
        self.close()
        widgets.call(self._on_close)

    def hints(self) -> list:
        return [("Enter", _("OK"))]


class Confirm(Dialog):
    """Question with an action button and a cancel button."""

    def __init__(self, app, title: str, text, action: str, on_confirm: Callable,
                 danger: bool = False):
        super().__init__(app)
        self._on_confirm = on_confirm
        bar = widgets.ButtonBar([
            widgets.Button(action, self._confirm, "danger" if danger else "primary"),
            widgets.Button(_("Cancel"), self.cancel),
        ])
        # Something that cannot be undone must not be the default.
        bar.focus_position = 1 if danger else 0
        self._bar = bar
        self._action = action
        body = widgets.TabPile([
            widgets.line(text),
            urwid.Divider(),
            urwid.Padding(bar, left=widgets.GUTTER, right=widgets.GUTTER),
        ])
        body.focus_position = 2
        self.widget = widgets.framed(body, title)

    def hints(self) -> list:
        if self._bar.focus_position == 0:
            return [("Enter", self._action), ("Esc", _("Cancel"))]
        return [("Enter", _("Cancel")), ("Tab", _("Next"))]

    def _confirm(self) -> None:
        self.close()
        self._on_confirm()


class Busy(Dialog):
    """Tells the user to wait while a task runs. Swallows all input."""

    closable = False
    _TRACK = 24
    _RUNNER = 6

    def __init__(self, app, text: str):
        super().__init__(app)
        self._step = 0
        self._label = urwid.Text(text)
        self._bar = urwid.Text("", wrap="clip")
        self._draw()
        body = urwid.Pile([widgets.line([self._label]), urwid.Divider(),
                           widgets.line([self._bar])])
        self.widget = widgets.framed(_Sink(body))

    def _draw(self) -> None:
        # A short runner travelling to and fro: work of unknown length.
        span = self._TRACK - self._RUNNER
        offset = self._step % (2 * span)
        if offset > span:
            offset = 2 * span - offset
        self._bar.set_text(widgets.markup(
            ("bar.track", theme.glyph("track") * offset),
            ("bar", theme.glyph("block") * self._RUNNER),
            ("bar.track", theme.glyph("track") * (span - offset))))

    def set_text(self, text: str) -> None:
        self._label.set_text(text)

    def advance(self) -> None:
        self._step += 1
        self._draw()

    def hints(self) -> list:
        return []


class _Sink(urwid.WidgetWrap):
    """Takes the focus and ignores every key."""

    def selectable(self):
        return True

    def keypress(self, size, key):
        return None


class Login(Dialog):
    """Asks for the credentials of a system account."""

    def __init__(self, app, on_success: Callable):
        super().__init__(app)
        self._on_success = on_success
        self._name = ""
        self._user = widgets.Field(_("User"), "root", label_width=14)
        self._password = widgets.Field(_("Password"), "", mask="*", label_width=14,
                                       on_submit=self._submit)
        self._error = urwid.Text("")
        self._pile = widgets.TabPile([
            widgets.line(("muted", _("Log in to change settings."))),
            urwid.Divider(),
            self._user,
            self._password,
            widgets.buttons(
                widgets.Button(_("Login"), self._submit, "primary"),
                widgets.Button(_("Cancel"), self.cancel)),
            urwid.Divider(),
            widgets.line([self._error]),
        ])
        self._pile.focus_position = 3
        self.widget = widgets.framed(self._pile, _("Login"))

    def _submit(self) -> None:
        user = self._user.value.strip()
        password = self._password.value
        if not user or not password:
            return
        self._name = user

        def check(_progress):
            if not util.pam_available():
                return "nopam"
            started = time.monotonic()
            if util.may_administer(user) and util.authenticate_user(user, password):
                return "ok"
            # Same delay for all, or it would tell who may administer.
            time.sleep(max(0.0, 3 - (time.monotonic() - started)))
            return "wrong"

        self.app.run_task(_("Checking credentials"), check, self._checked)

    def _checked(self, result, error) -> None:
        self._password.value = ""
        if result == "nopam" and not error:
            self._error.set_text(("bad", _("Logging in is not possible: python3-pamela "
                                           "is not installed.")))
            self._pile.focus_position = 3
            return
        if result == "ok" and not error:
            syslog.syslog(syslog.LOG_AUTHPRIV | syslog.LOG_NOTICE,
                          "Console unlocked by %s" % self._name)
            self.close()
            self._on_success()
            return
        syslog.syslog(syslog.LOG_AUTHPRIV | syslog.LOG_NOTICE,
                      "Failed console login as %s" % self._name)
        self._error.set_text(("bad", _("Incorrect credentials. Access denied!")))
        self._pile.focus_position = 3


class Picker(Dialog):
    """Pick one entry of a long list; typing narrows the list down."""

    width = 64

    def __init__(self, app, title: str, choices: List[str], current: str,
                 on_choose: Callable[[str], None]):
        super().__init__(app)
        self.height = max(12, min(28, app.size()[1] - 6))
        self._on_choose = on_choose
        self._body = _PickerBody(choices, current, self._chosen)
        self.widget = widgets.framed(self._body, title)

    def _chosen(self, value: str) -> None:
        self.close()
        self._on_choose(value)

    def hints(self) -> list:
        return [(theme.glyph("up") + theme.glyph("down"), _("Select")),
                ("A-Z", _("Filter")), ("Enter", _("Apply")), ("Esc", _("Cancel"))]


def _squash(text: str) -> str:
    """Lower-case text without anything but letters and digits."""
    return "".join(char for char in text.lower() if char.isalnum())


class _PickerItem(urwid.WidgetWrap):
    def __init__(self, value: str, current: bool, on_click: Callable):
        self.value = value
        self._on_click = on_click
        mark = ("good", theme.glyph("dot")) if current else " "
        text = urwid.Text([mark, " ", value], wrap="clip")
        super().__init__(widgets.highlight(text))

    def selectable(self):
        return True

    def move_cursor_to_coords(self, size, col, row):
        return True

    def keypress(self, size, key):
        return key

    def mouse_event(self, size, event, button, col, row, focus):
        if not widgets.clicked(event, button):
            return False
        widgets.call(self._on_click, self.value)
        return True


class _PickerBody(urwid.WidgetWrap):
    """Filter line above a list of matching entries."""

    _LIST_KEYS = ("up", "down", "page up", "page down")

    def __init__(self, choices: List[str], current: str, on_choose: Callable):
        self._choices = list(choices)
        self._plain = [(choice, _squash(choice)) for choice in self._choices]
        self._current = current
        self._on_choose = on_choose
        self._query = ""
        # The list keeps the focus so that its current row stays highlighted;
        # the filter line is drawn and edited by hand.
        self._filter = urwid.Text("", wrap="clip")
        self._count = urwid.Text("", align="right")
        self._walker = urwid.SimpleFocusListWalker([])
        self._list = urwid.ListBox(self._walker)
        head = widgets.line([self._filter, (14, self._count)])
        # The list is sunk into the dialog like an input.
        inset = urwid.AttrMap(
            urwid.Padding(widgets.ScrollPane(self._list), left=1),
            theme.context("page"))
        super().__init__(urwid.Pile([
            ("pack", head), ("pack", urwid.Divider()),
            urwid.Padding(inset, left=widgets.GUTTER - 1, right=widgets.GUTTER - 1),
        ], focus_item=2))
        self._fill()

    def _fill(self) -> None:
        # Punctuation is ignored, so "enus" finds en_US.UTF-8 and
        # "europe ber" finds Europe/Berlin.
        words = [_squash(word) for word in self._query.split()]
        matches = [choice for choice, plain in self._plain
                   if all(word in plain for word in words)]
        # urwid 2.x fails to draw an empty ListBox after its focus moved.
        self._walker[:] = [
            _PickerItem(choice, choice == self._current, self._on_choose)
            for choice in matches] or [urwid.Text(("muted", _("No matches")))]
        self._filter.set_text(widgets.markup(
            ("muted", _("Filter") + "  "), ("title", self._query),
            ("accent", theme.glyph("lhalf"))))
        self._count.set_text(("muted", "%d / %d" % (len(matches), len(self._choices))))
        if self._current in matches:
            self._list.set_focus(matches.index(self._current))
            self._list.set_focus_valign("middle")
        else:
            self._list.set_focus(0)

    def selectable(self):
        return True

    def _list_size(self, size):
        # Two rows go to the filter line and the gap below it; the columns
        # to the margins, the inset's padding and the scroll mark.
        return (max(1, size[0] - 2 * widgets.GUTTER), max(1, size[1] - 2))

    def keypress(self, size, key):
        if key == "enter":
            if isinstance(self._list.focus, _PickerItem):
                self._on_choose(self._list.focus.value)
            return None
        if key in ("home", "end"):
            self._list.set_focus(0 if key == "home" else len(self._walker) - 1)
            return None
        if key in self._LIST_KEYS:
            self._list.keypress(self._list_size(size), key)
            return None
        if key == "backspace":
            self._query = self._query[:-1]
        elif key == "ctrl u":
            self._query = ""
        elif len(key) == 1 and key.isprintable():
            self._query += key
        else:
            return key
        self._fill()
        return None
