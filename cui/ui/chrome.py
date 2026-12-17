# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""The fixed parts of the screen: the sidebar and the line of key hints."""
from typing import Callable, Dict, List, Optional

import urwid

from cui import util
from cui.ui import theme, widgets


class _Item(urwid.WidgetWrap):
    """Sidebar entry of a page."""

    def __init__(self, page, tight: bool = False):
        self.page = page
        self._attr = urwid.AttrMap(
            widgets.row_frame(urwid.Text(page.label(), wrap="clip"), tight),
            widgets.ROW_IDLE, widgets.row_focus())
        super().__init__(self._attr)

    def mark(self, selected: bool) -> None:
        """Show whether this entry's page is the one on display."""
        if not selected:
            self._attr.set_attr_map(widgets.ROW_IDLE)
            return
        # The page stays marked while the focus is over in the page itself,
        # only the colored edge goes pale.
        current = dict(widgets.row_focus())
        current["row.mark"] = "sel.mark.idle"
        self._attr.set_attr_map(current)

    def selectable(self):
        return True

    def move_cursor_to_coords(self, size, col, row):
        return True

    def keypress(self, size, key):
        return key

    def mouse_event(self, size, event, button, col, row, focus):
        # The list has moved the highlight here already; the sidebar does
        # the rest once it hears that an entry was hit.
        return widgets.clicked(event, button)


class Sidebar(urwid.WidgetWrap):
    """Brand, grouped list of pages, and the machine's name at the bottom.

    on_select(page) is called when the highlighted entry changes, on_open()
    when the user wants to work with the page.
    """

    def __init__(self, groups: list, on_select: Callable, on_open: Callable,
                 compact: bool = False, art: Optional[list] = None):
        self._on_select = on_select
        self._on_open = on_open
        self._compact = compact
        # The logo as lines of markup, where the terminal can show it at
        # the resolution of the screen.
        self._art = art
        # Text starts where the entries start, which sit tighter when the
        # sidebar is narrow.
        self._gutter = 3 if compact else widgets.GUTTER
        self._items = {}  # type: Dict[str, _Item]
        self._current = None
        rows = []  # type: List[urwid.Widget]
        for label, pages in groups:
            rows.append(urwid.Divider())
            rows.append(self._line(urwid.Text(("muted", util.upper(label)), wrap="clip")))
            if not compact:
                rows.append(urwid.Divider())
            for page in pages:
                item = _Item(page, compact)
                self._items[page.key] = item
                rows.append(item)
        self._list = urwid.ListBox(urwid.SimpleFocusListWalker(rows))
        self._host = urwid.Text("", wrap="clip")
        self._address = urwid.Text("", wrap="clip")
        self._state = urwid.Text("", wrap="clip")
        self._clock = urwid.Text("", align="right", wrap="clip")
        frame = urwid.Frame(self._list, header=self._brand(), footer=self._foot())
        body = urwid.AttrMap(frame, theme.context("card"))
        top = urwid.AttrMap(urwid.Divider(theme.glyph("lower")), "edge.card")
        bottom = urwid.AttrMap(urwid.Divider(theme.glyph("upper")), "edge.card")
        super().__init__(urwid.Pile([("pack", top), body, ("pack", bottom)]))

    def _line(self, widget: urwid.Widget) -> urwid.Widget:
        return urwid.Padding(widget, left=self._gutter, right=self._gutter)

    def _brand(self) -> urwid.Widget:
        if not self._art:
            # Characters alone do not make a logo worth the name, so a
            # terminal that cannot show the real one gets the name.
            named = self._line(urwid.Text(
                [("brand", theme.glyph("brand")), " ", ("title", "grommunio"),
                 ("muted", " console")], wrap="clip"))
            if self._compact:
                return named
            return urwid.Pile([urwid.Divider(), named, urwid.Divider()])
        picture = urwid.Pile([urwid.Text(line, wrap="clip")
                              for line in self._art])
        width = sum(widgets.text_width(part if isinstance(part, str) else part[1])
                    for part in self._art[0])
        # The name sits beside the middle of the logo.
        name = urwid.Pile([
            urwid.Divider(top=max(0, len(self._art) // 2 - 2)),
            urwid.Text(("title", "grommunio"), wrap="clip"),
            urwid.Text(("muted", "console"), wrap="clip")])
        brand = urwid.Columns([(width, picture), name], dividechars=2)
        return urwid.Pile([urwid.Divider(),
                           urwid.Padding(brand, left=widgets.GUTTER, right=1),
                           urwid.Divider()])

    def _foot(self) -> urwid.Widget:
        status = urwid.Columns([self._state, ("pack", self._clock)], dividechars=1)
        if self._compact:
            return urwid.Pile([self._line(self._host), self._line(status)])
        rule = urwid.AttrMap(urwid.Divider(theme.glyph("hline")), "faint")
        return urwid.Pile([
            self._line(rule),
            urwid.Divider(),
            self._line(self._host),
            self._line(self._address),
            urwid.Divider(),
            self._line(status),
        ])

    def update(self, host: str, address: str, state, clock: str) -> None:
        """Refresh the lines at the bottom. state is markup."""
        self._host.set_text(("title", host))
        self._address.set_text(("muted", address))
        self._state.set_text(state)
        self._clock.set_text(("muted", clock))

    def _positions(self) -> List[int]:
        return [index for index, row in enumerate(self._list.body)
                if isinstance(row, _Item)]

    def _sync(self) -> None:
        """Tell the application if another entry got the highlight.

        Deliberately not driven by the list's change signal: while it settles
        a new focus the list visits the old entry once more.
        """
        item = self._list.focus
        if not isinstance(item, _Item) or item is self._current:
            return
        if self._current is not None:
            self._current.mark(False)
        self._current = item
        item.mark(True)
        self._on_select(item.page)

    def select(self, key: str) -> None:
        """Highlight the entry of the page called key."""
        item = self._items.get(key)
        if item is not None:
            self._list.set_focus(self._list.body.index(item))
            self._sync()

    def _jump(self, letter: str) -> bool:
        """Go to the next entry starting with letter."""
        positions = self._positions()
        if not positions:
            return False
        start = positions.index(self._list.focus_position) \
            if self._list.focus_position in positions else -1
        for offset in range(1, len(positions) + 1):
            position = positions[(start + offset) % len(positions)]
            if self._list.body[position].page.label().lower().startswith(letter):
                self._list.set_focus(position)
                return True
        return False

    def keypress(self, size, key):
        if key in ("enter", "right", "tab", " "):
            self._on_open()
            return None
        positions = self._positions()
        if key in ("home", "end") and positions:
            self._list.set_focus(positions[0] if key == "home" else positions[-1])
        elif len(key) == 1 and key.isalpha() and self._jump(key.lower()):
            key = None
        else:
            key = super().keypress(size, key)
            # Past the last entry the list starts over, and the other way
            # round.
            if key in ("up", "down") and positions:
                self._list.set_focus(positions[-1] if key == "up" else positions[0])
        self._sync()
        if key in ("up", "down", "page up", "page down", "left", "home", "end"):
            return None
        return key

    def mouse_event(self, size, event, button, col, row, focus):
        # A click opens the page, the wheel only moves the highlight.
        if not self._w.mouse_event(size, event, button, col, row, focus):
            return False
        self._sync()
        if widgets.clicked(event, button):
            self._on_open()
        return True


def _key_name(shown: str) -> str:
    """urwid name of the key a hint shows; empty if it is not one key."""
    name = shown.lower()
    if name in ("enter", "esc", "tab"):
        return name
    if len(name) == 1 and name.isalnum():
        return name
    if name[:1] == "f" and name[1:].isdigit():
        return name
    return ""


class Hints(urwid.WidgetWrap):
    """Key hints on the left, the latest notification on the right.

    on_key(name) is called when a hint is clicked with the mouse.
    """

    def __init__(self, on_key: Optional[Callable] = None):
        self._on_key = on_key
        self._hints = urwid.Text("", wrap="clip")
        self._toast = urwid.Text("", align="right", wrap="clip")
        self._items = []  # type: list
        self._spots = []  # type: list
        self._toast_width = 0
        self._toast_full = ("", "good")
        self._toast_room = None  # type: Optional[int]
        self._shown = None
        super().__init__(urwid.Columns([self._hints, ("pack", self._toast)]))

    def set_hints(self, hints: list) -> None:
        """hints is a list of (key, description), the most useful ones first."""
        if hints != self._items:
            self._items = list(hints)
            # The text is only made when drawing, as it depends on the width.
            self._invalidate()

    def set_toast(self, text: str = "", kind: str = "good") -> None:
        self._toast_full = (text, kind)
        self._toast_room = None
        if not text:
            self._toast_width = 0
            self._toast.set_text("")

    def _fit_toast(self, width: int) -> None:
        """Cut a notification that would not fit, or urwid drops it with the hints."""
        text, kind = self._toast_full
        if not text or self._toast_room == width:
            return
        self._toast_room = width
        room = max(1, width - 5)
        if widgets.text_width(text) > room:
            while text and widgets.text_width(text + "...") > room:
                text = text[:-1]
            text += "..."
        self._toast_width = widgets.text_width(text) + 4
        self._toast.set_text([("bad" if kind == "bad" else "good",
                               "  " + theme.glyph("dot") + " "), ("soft", text)])

    def _fit(self, width: int) -> None:
        """Show as many hints as fit; half a hint would only be noise."""
        room = width - self._toast_width
        if (self._items, room) == self._shown:
            return
        self._shown = (list(self._items), room)
        gap = "  " if widgets.compact() else "   "
        markup = []
        self._spots = []
        used = 0
        for key, label in self._items:
            need = widgets.text_width(key) + 1 + widgets.text_width(label)
            if used + need > room:
                break
            markup += [("soft", key), ("muted", " %s%s" % (label, gap))]
            self._spots.append((used, used + need, _key_name(key)))
            used += need + len(gap)
        self._hints.set_text(markup or "")

    def render(self, size, focus=False):
        self._fit_toast(size[0])
        self._fit(size[0])
        return super().render(size, focus)

    def mouse_event(self, size, event, button, col, row, focus):
        if not widgets.clicked(event, button):
            return False
        for start, end, key in self._spots:
            if start <= col < end and key:
                widgets.call(self._on_key, key)
                return True
        return False
