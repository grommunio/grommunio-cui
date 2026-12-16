# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Log viewer for the services grommunio-admin knows about."""
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple

import urwid
import yaml

from cui import util
from cui.ui import theme, widgets
from cui.ui.pages import base

try:
    from systemd import journal
except ImportError:  # shown as a notice on the page
    journal = None

_ = util.init_localization()

_ADMIN = "/usr/sbin/grommunio-admin"
_FALLBACK = [("gromox-http", "gromox-http.service")]
_MIN_LINES = 200
_MAX_LINES = 10000
_STEP = 100
_STAMP = "%m-%d %H:%M:%S"
_STAMP_WIDTH = 14


def load_units() -> List[Tuple[str, str]]:
    """Return (name, systemd unit) of the logs configured in grommunio-admin."""
    units = []  # type: List[Tuple[str, str]]
    try:
        if not Path(_ADMIN).exists():
            raise FileNotFoundError(_ADMIN)
        out = subprocess.run(
            [_ADMIN, "config", "dump"], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=False, timeout=60).stdout.decode(errors="replace")
        logs = (yaml.safe_load(out) or {}).get("logs") or {}
        units = [(str(name), entry["source"]) for name, entry in logs.items()
                 if isinstance(entry, dict) and entry.get("source")]
    except Exception:  # pylint: disable=broad-except
        units = []
    units = units or list(_FALLBACK)
    from cui import webconsole  # pylint: disable=import-outside-toplevel
    if webconsole.installed() and all(unit != webconsole.UNIT for _name, unit in units):
        units.append(("web console", webconsole.UNIT))
    return units


def read_journal(unit: str, count: int) -> List[Tuple[int, str, str]]:
    """Return the last count entries of unit as (priority, time, message)."""
    reader = journal.Reader()
    reader.this_boot()
    reader.add_match(_SYSTEMD_UNIT=unit)
    reader.seek_tail()
    entries = []
    while len(entries) < count:
        entry = reader.get_previous()
        if not entry:
            break
        stamp = entry.get("__REALTIME_TIMESTAMP")
        message = entry.get("MESSAGE", "")
        if isinstance(message, bytes):
            message = message.decode(errors="replace")
        try:
            priority = int(entry.get("PRIORITY", 6))
        except (TypeError, ValueError):
            priority = 6
        entries.append((priority,
                        stamp.strftime(_STAMP) if stamp else "",
                        str(message)))
    entries.reverse()
    return entries


class _Tabs(urwid.Widget):
    """The services as a row of tabs: as many as fit, around the chosen one."""

    _sizing = frozenset(["flow"])

    def __init__(self, on_pick):
        super().__init__()
        self._on_pick = on_pick
        self._names = []  # type: List[str]
        self._chosen = 0
        self._spots = []  # type: List[Tuple[int, int, int]]

    def show(self, names: List[str], chosen: int) -> None:
        """Draw the tabs around the chosen one; names[i] belongs to unit i."""
        self._names = list(names)
        self._chosen = chosen
        self._invalidate()

    def rows(self, size, focus=False):
        return 1

    def _window(self, cols: int) -> Tuple[int, int]:
        """First and last index of the tabs that fit into cols."""
        widths = [widgets.text_width(name) + 4 for name in self._names]
        if not widths:
            return 0, -1
        low = high = max(0, min(self._chosen, len(widths) - 1))
        used = widths[low]
        grown = True
        while grown:
            grown = False
            if high + 1 < len(widths) and used + widths[high + 1] <= cols:
                high += 1
                used += widths[high]
                grown = True
            if low > 0 and used + widths[low - 1] <= cols:
                low -= 1
                used += widths[low]
                grown = True
        return low, high

    def render(self, size, focus=False):
        low, high = self._window(size[0])
        markup = []
        spots = []
        column = 0
        for index in range(low, high + 1):
            name = self._names[index]
            if index == self._chosen:
                # The soft ends of a button.
                markup += [("edge.sel", theme.glyph("rhalf")), ("sel", " %s " % name),
                           ("edge.sel", theme.glyph("lhalf"))]
            else:
                markup.append(("muted", "  %s  " % name))
            width = widgets.text_width(name) + 4
            spots.append((column, column + width, index))
            column += width
        self._spots = spots
        return urwid.Text(markup or "", wrap="clip").render((size[0],), focus)

    def mouse_event(self, size, event, button, col, row, focus):
        if not widgets.clicked(event, button):
            return False
        for start, end, index in self._spots:
            if start <= col < end:
                widgets.call(self._on_pick, index)
                return True
        return False


class Logs(base.Page):
    """Journal of one unit at a time. Readable without logging in, as an
    operator asking for help needs it before anything else works."""

    key = "logs"
    protected = False

    def __init__(self, app):
        super().__init__(app)
        self._units = None  # type: Optional[List[Tuple[str, str]]]
        self._index = 0
        self._count = _MIN_LINES
        self._view = None

    def label(self) -> str:
        return _("Logs")

    def intro(self) -> str:
        return _("Messages of the grommunio services since the last boot.")

    def has_inputs(self) -> bool:
        return True

    def hints(self) -> list:
        arrows = theme.glyph("left") + theme.glyph("right")
        return [(arrows, _("Service")), ("+/-", _("Lines")), ("R", _("Reload"))]

    def leave(self) -> None:
        self._view = None

    def widget(self) -> urwid.Widget:
        self._tabs = _Tabs(self._pick)
        self._size = urwid.Text("", align="right", wrap="clip")
        self._lines = urwid.SimpleFocusListWalker([])
        self._list = urwid.ListBox(self._lines)
        head = self.heading() + [
            urwid.Columns([self._tabs, ("pack", self._size)], dividechars=2),
        ]
        listing = urwid.Padding(widgets.ScrollPane(self._list),
                                left=widgets.GUTTER - 1, right=1)
        # The column to the right is where other pages have their scroll
        # mark; leaving it free keeps all pages equally wide.
        self._view = urwid.Padding(urwid.Pile(
            [("pack", row) for row in head] + [widgets.panel(listing)]), right=1)
        if journal is None:
            self._message(_("The Python module for the systemd journal is not installed."))
        elif self._units is None:
            # Asking grommunio-admin takes a moment; do not block the UI.
            self._message(_("One moment, please ..."))
            self.app.background(load_units, self._units_loaded)
        else:
            self._show()
        return self._view

    def _message(self, text: str) -> None:
        self._lines[:] = [urwid.Text(("muted", text))]

    def _units_loaded(self, units, _error) -> None:
        self._units = units or list(_FALLBACK)
        for index, (name, _unit) in enumerate(self._units):
            if name == "Gromox http":
                self._index = index
        if self._view is not None:
            self._show()

    def _show(self) -> None:
        """Load the journal of the current unit into the list."""
        index = self._index
        self._tabs.show(
            [unit[:-8] if unit.endswith(".service") else unit
             for _name, unit in self._units], index)
        self._size.set_text(("muted", _("%d lines") % self._count))
        try:
            entries = read_journal(self._units[index][1], self._count)
        except Exception as exc:  # pylint: disable=broad-except
            self._message(str(exc))
            return
        if not entries:
            self._message(_("No messages."))
            return
        rows = []
        # On a small terminal the time of day has to do.
        span = 8 if widgets.compact() else _STAMP_WIDTH
        for priority, stamp, message in entries:
            tone = "bad" if priority <= 3 else "warn" if priority == 4 else "body"
            # A long message wraps below its own start, not below the time.
            rows.append(urwid.Columns([
                (span, urwid.Text(("muted", stamp[-span:]), wrap="clip")),
                urwid.Text((tone, message))], dividechars=2))
        self._lines[:] = rows
        self._list.set_focus(len(rows) - 1)

    def _pick(self, index: int) -> None:
        """A tab was clicked."""
        if self._view is not None and self._units and journal is not None:
            self._index = index
            self._show()

    def keypress(self, key: str) -> Optional[str]:
        if self._view is None or not self._units or journal is None:
            return key
        if key in ("left", "right"):
            step = -1 if key == "left" else 1
            self._index = max(0, min(len(self._units) - 1, self._index + step))
        elif key in ("+", "-"):
            step = _STEP if key == "+" else -_STEP
            self._count = max(_MIN_LINES, min(_MAX_LINES, self._count + step))
        elif key in ("home", "end"):
            if self._lines:
                self._list.set_focus(0 if key == "home" else len(self._lines) - 1)
            return None
        elif key not in ("r", "R"):
            return key
        self._show()
        return None
