# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Building blocks of the console user interface.

Layout grid: inside a card or dialog, text starts GUTTER columns from the
edge. Rows that can take the focus use those columns for the ends of their
highlight and the colored mark; static lines are simply padded.
"""
from typing import Callable, List, Optional

import urwid

from cui.ui import theme

BACKTAB = ("shift tab", "meta tab")
GUTTER = 4
# Inputs do not grow beyond this, however wide the card is.
INPUT_WIDTH = 56

_density = {"compact": False}
_error_handler = None  # type: Optional[Callable[[Exception], None]]


def set_compact(flag: bool) -> None:
    """Switch to the tighter spacing meant for small terminals."""
    _density["compact"] = bool(flag)


def compact() -> bool:
    """True while the terminal is small and blank lines are a luxury."""
    return _density["compact"]


def label_span() -> int:
    """Width of the label column of forms. Values start at the same column
    in inputs, settings and plain information lines."""
    return 20 if compact() else 22


def set_error_handler(handler: Optional[Callable[[Exception], None]]) -> None:
    """Route exceptions raised by widget callbacks to handler."""
    global _error_handler  # pylint: disable=global-statement
    _error_handler = handler


def call(callback: Optional[Callable], *args):
    """Run a widget callback; a failure must not take the whole UI down."""
    if callback is None:
        return None
    try:
        return callback(*args)
    except urwid.ExitMainLoop:
        raise
    except Exception as exc:  # pylint: disable=broad-except
        if _error_handler is None:
            raise
        _error_handler(exc)
        return None


def text_width(text: str) -> int:
    """Number of screen columns text occupies."""
    return urwid.calc_width(text, 0, len(text))


def markup(*parts) -> list:
    """Return text markup made of parts, leaving out the empty ones.

    urwid cuts a line short at a part without text that sits between two
    others, and what lies below a dialog then shows through.
    """
    return [part for part in parts
            if (part[1] if isinstance(part, tuple) else part)]


def clicked(event: str, button: int) -> bool:
    """True for a press of the left mouse button."""
    return button == 1 and "press" in event


# "row.pad" is the margin beside the highlight; it never takes its color.
ROW_IDLE = {"row.end": "hidden", "row.mark": "hidden", "row.pad": "hidden"}
_FOCUS = {}  # type: dict


def row_focus() -> dict:
    """Styles of a row while it has the focus: lifted and brighter."""
    if not _FOCUS:
        _FOCUS.update(theme.context("raised"))
        _FOCUS[None] = _FOCUS["body"] = "sel"
        _FOCUS["muted"] = theme.styled("soft", "raised")
        _FOCUS["row.end"] = "edge.sel"
        _FOCUS["row.mark"] = "sel.mark"
        _FOCUS["row.pad"] = "hidden"
    return _FOCUS


def _step(selectable: List[bool], current: int, direction: int,
          wrap: bool = True) -> Optional[int]:
    """Next selectable index after current in direction."""
    count = len(selectable)
    for offset in range(1, count + 1):
        index = current + direction * offset
        if not 0 <= index < count:
            if not wrap:
                return None
            index %= count
        if selectable[index]:
            return index
    return None


def _live(container) -> bool:
    """Whether the child in focus of a container can take the focus now.

    Newer urwid versions remember this from the moment a container was
    filled. That misses a button which one of its rows receives later.
    """
    widget = container.focus
    return widget is not None and widget.selectable()


def _enter(widget: urwid.Widget, last: bool) -> None:
    """Tab arrives at widget: put the focus on its first or last input."""
    for _depth in range(8):
        if hasattr(widget, "enter"):
            widget.enter(last)
            return
        inner = getattr(widget, "original_widget", None)
        if inner is None or inner is widget:
            return
        widget = inner


class Button(urwid.WidgetWrap):
    """Push button drawn as a filled area with half-cell wide ends.

    kind is "plain", "primary" for the main action of a form, or "danger".
    """

    def __init__(self, label: str, on_press: Optional[Callable] = None,
                 kind: str = "plain"):
        self.label = label
        body = " %s " % label
        self.width = text_width(body) + 2
        # A cursor position behind the text keeps the cursor hidden.
        icon = urwid.SelectableIcon(body, len(body) + 1)
        icon.set_wrap_mode("clip")
        pill = urwid.Columns([
            (1, urwid.Text(("end", theme.glyph("rhalf")))),
            (text_width(body), icon),
            (1, urwid.Text(("end", theme.glyph("lhalf")))),
        ])
        danger = kind == "danger"
        self._on_press = on_press
        super().__init__(urwid.AttrMap(
            pill,
            {None: "btn.%s" % kind, "end": "edge.plain"},
            {None: "btn.danger.focus" if danger else "btn.focus",
             "end": "edge.danger" if danger else "edge.focus"}))

    def keypress(self, size, key):
        if key not in ("enter", " "):
            return key
        call(self._on_press)
        return None

    def mouse_event(self, size, event, button, col, row, focus):
        if not clicked(event, button):
            return False
        call(self._on_press)
        return True


class TabColumns(urwid.Columns):
    """Columns in which Tab visits every input before leaving the row."""

    def selectable(self):
        return _live(self)

    def _inputs(self) -> List[bool]:
        """Which columns can take the focus."""
        return [widget.selectable() for widget, _options in self.contents]

    def enter(self, last: bool) -> None:
        """Focus the first or the last input of the row."""
        positions = [i for i, flag in enumerate(self._inputs()) if flag]
        if positions:
            self.focus_position = positions[-1] if last else positions[0]
            _enter(self.contents[self.focus_position][0], last)

    def keypress(self, size, key):
        key = super().keypress(size, key)
        if key != "tab" and key not in BACKTAB:
            return key
        direction = 1 if key == "tab" else -1
        target = _step(self._inputs(), self.focus_position, direction, wrap=False)
        if target is None:
            return key
        self.focus_position = target
        _enter(self.contents[target][0], direction < 0)
        return None


class ButtonBar(TabColumns):
    """Row of buttons."""

    _entered = False

    def __init__(self, buttons: List[Button]):
        super().__init__([(button.width, button) for button in buttons],
                         dividechars=2)

    def enter(self, last: bool) -> None:
        super().enter(last)
        self._entered = True

    def move_cursor_to_coords(self, size, col, row):
        # Called when the row gains the focus. Columns would pick the button
        # nearest to the old cursor column. The cursor usually comes from an
        # input further right, so that would be the last button; start at
        # the first one instead, or where Tab has put the focus.
        if self._entered:
            self._entered = False
        else:
            super().enter(False)
        return True


class Field(urwid.WidgetWrap):
    """Labelled text input with room for an error message below."""

    def __init__(self, label: str, value: str = "", mask: Optional[str] = None,
                 multiline: bool = False, label_width: Optional[int] = None,
                 on_submit: Optional[Callable] = None):
        if label_width is None:
            label_width = label_span()
        self.label = label
        self.multiline = multiline
        self.on_submit = on_submit
        self._label_width = label_width
        self.edit = urwid.Edit("", value or "", multiline=multiline, mask=mask)
        mark = urwid.AttrMap(urwid.SolidFill(theme.glyph("lhalf")), "input.mark")
        inner = urwid.Columns(
            [(1, mark), (1, urwid.Text("")), self.edit, (1, urwid.Text(""))],
            box_columns=[0])
        box = urwid.AttrMap(
            inner, {None: "input"},
            {None: "input.focus", "input.mark": "input.focus.mark"})
        row = urwid.Columns([(label_width, urwid.Text(("muted", label))),
                             Narrow(box, INPUT_WIDTH)])
        # The blank line keeps stacked inputs from merging into one block.
        self._pile = urwid.Pile([row, urwid.Divider()])
        super().__init__(urwid.Padding(self._pile, left=GUTTER, right=GUTTER))

    @property
    def value(self) -> str:
        return self.edit.edit_text

    @value.setter
    def value(self, text: str) -> None:
        self.edit.set_edit_text(text or "")
        self.edit.set_edit_pos(len(text or ""))

    def set_error(self, message: str = "") -> None:
        """Show message below the input, or remove it when empty."""
        del self._pile.contents[1:-1]
        if message:
            # Line the message up with the text inside the input.
            row = urwid.Columns([(self._label_width + 2, urwid.Text("")),
                                 urwid.Text(("bad", message))])
            self._pile.contents.insert(1, (row, self._pile.options("pack")))

    def move_cursor_to_coords(self, size, col, row):
        # Arriving from the line above or below, a one-line input is edited
        # at its end, not at whatever column the cursor came from.
        if self.multiline:
            return super().move_cursor_to_coords(size, col, row)
        self.edit.set_edit_pos(len(self.edit.edit_text))
        return True

    def keypress(self, size, key):
        key = super().keypress(size, key)
        if key != "enter" or self.multiline:
            return key
        if self.on_submit is None:
            # Enter confirms an input and moves on, as Tab does.
            return "tab"
        call(self.on_submit)
        return None


def _toggle_icons(mark: str) -> dict:
    """Icons of a check box or radio button: a small box, filled when set."""
    left, right = theme.glyph("box.l"), theme.glyph("box.r")

    def icon(edge: str, fill: str, char: str) -> urwid.SelectableIcon:
        # A cursor position behind the text keeps the cursor hidden.
        return urwid.SelectableIcon(
            [(edge, left), (fill, char), (edge, right)], 4)

    return {
        True: icon("tick.edge", "tick", mark),
        False: icon("tick.off.edge", "tick.off", " "),
        "mixed": icon("tick.off.edge", "tick.off", "-"),
    }


class Check(urwid.CheckBox):
    """Check box drawn as a small box that is filled when set."""

    reserve_columns = 4

    def __init__(self, label: str, state: bool = False,
                 on_change: Optional[Callable[[bool], None]] = None):
        self.states = _toggle_icons(theme.glyph("tick"))
        super().__init__(label, state)
        if on_change:
            urwid.connect_signal(
                self, "change", lambda _widget, new: call(on_change, new))


class Radio(urwid.RadioButton):
    """Radio button, drawn like a check box with a dot in it."""

    reserve_columns = 4

    def __init__(self, group: list, label: str, state: bool = False,
                 on_change: Optional[Callable[[bool], None]] = None):
        self.states = _toggle_icons(theme.glyph("radio"))
        super().__init__(group, label, state)
        if on_change:
            urwid.connect_signal(
                self, "change", lambda _widget, new: call(on_change, new))


def row_frame(content: urwid.Widget, tight: bool = False) -> urwid.Widget:
    """Frame content with the ends and the mark of the focus highlight.

    tight leaves out the margins, which a narrow sidebar cannot afford.
    """
    pad = [] if tight else [(GUTTER - 3, urwid.Text(("row.pad", " ")))]
    return urwid.Columns(pad + [
        (1, urwid.Text(("row.end", theme.glyph("rhalf")))),
        (1, urwid.Text(("row.mark", theme.glyph("lhalf")))),
        (1, urwid.Text("")),
        content,
        (1 if tight else GUTTER - 2, urwid.Text("")),
        (1, urwid.Text(("row.end", theme.glyph("lhalf")))),
    ] + pad)


def highlight(widget: urwid.Widget) -> urwid.AttrMap:
    """Give a selectable widget the focus highlight of a row."""
    return urwid.AttrMap(row_frame(widget), ROW_IDLE, row_focus())


def focusable(widget: urwid.Widget) -> urwid.AttrMap:
    """Lift a selectable widget while it has the focus, without the row."""
    return urwid.AttrMap(widget, None, row_focus())


def cells(parts: list) -> urwid.Widget:
    """Lay out cells in a line.

    A part is either markup or a widget, taking the remaining width, or
    (width, markup or widget).
    """
    def cell(content):
        if isinstance(content, urwid.Widget):
            return content
        return urwid.Text(content, wrap="clip")

    columns = []
    for part in parts:
        if isinstance(part, tuple) and len(part) == 2 and isinstance(part[0], int):
            columns.append((part[0], cell(part[1])))
        else:
            columns.append(cell(part))
    return urwid.Columns(columns, dividechars=2)


def line(parts) -> urwid.Widget:
    """Static line on the layout grid; parts as for cells(), or markup."""
    if not isinstance(parts, list):
        parts = [urwid.Text(parts)]
    return urwid.Padding(cells(parts), left=GUTTER, right=GUTTER)


class Row(urwid.WidgetWrap):
    """Selectable line of cells, see cells()."""

    def __init__(self, parts: list, on_activate: Optional[Callable] = None):
        self._on_activate = on_activate
        super().__init__(highlight(cells(parts)))

    def selectable(self):
        return True

    def move_cursor_to_coords(self, size, col, row):
        # There is no cursor to place, but saying so would make the list
        # look for another row to focus.
        return True

    def keypress(self, size, key):
        if key in ("enter", " ") and self._on_activate:
            call(self._on_activate)
            return None
        return key

    def mouse_event(self, size, event, button, col, row, focus):
        if not clicked(event, button) or not self._on_activate:
            return False
        call(self._on_activate)
        return True


def info(label: str, value, label_width: Optional[int] = None) -> urwid.Widget:
    """Static 'label  value' line. value is markup or a widget."""
    if not isinstance(value, urwid.Widget):
        # Unlike the cells of a table, a long value may take several lines.
        value = urwid.Text(value)
    return line([(label_width or label_span(), ("muted", label)), value])


def setting(label: str, value, on_activate: Callable,
            label_width: Optional[int] = None) -> Row:
    """A value that is changed in a dialog of its own."""
    return Row([(label_width or label_span(), ("muted", label)), value,
                (text_width(theme.glyph("more")), ("muted", theme.glyph("more")))],
               on_activate)


def buttons(*items: Button) -> urwid.Widget:
    """Button row on the layout grid."""
    return urwid.Padding(ButtonBar(list(items)), left=GUTTER, right=GUTTER)


def button_rows(items: List[Button], width: int) -> List[urwid.Widget]:
    """Buttons for a card width columns wide, in as many rows as needed."""
    room = width - 2 * GUTTER
    rows, row, used = [], [], 0
    for item in items:
        need = item.width + (2 if row else 0)
        if row and used + need > room:
            rows.append(buttons(*row))
            row, used, need = [], 0, item.width
        row.append(item)
        used += need
    if row:
        rows.append(buttons(*row))
    return rows


def meter(fraction: float, width: int = 20) -> list:
    """Markup of a horizontal bar filled to fraction (0..1)."""
    filled = int(round(max(0.0, min(1.0, fraction)) * width))
    return markup(("bar", theme.glyph("block") * filled),
                  ("bar.track", theme.glyph("track") * (width - filled)))


class TabPile(urwid.Pile):
    """Pile in which Tab and Shift+Tab walk through the inputs.

    With wrap the walk starts over at the other end, as in a dialog; without
    it the keys are passed on once the last input is left.
    """

    def __init__(self, widgets: list, wrap: bool = True):
        self._wrap = wrap
        super().__init__(widgets)

    def selectable(self):
        return _live(self)

    def enter(self, last: bool) -> None:
        """Focus the first or the last input."""
        positions = [i for i, (widget, _options) in enumerate(self.contents)
                     if widget.selectable()]
        if positions:
            self.focus_position = positions[-1] if last else positions[0]
            _enter(self.contents[self.focus_position][0], last)

    def focus_on(self, widget: urwid.Widget) -> bool:
        """Move the focus to widget if it is one of the rows."""
        for position, (candidate, _options) in enumerate(self.contents):
            if candidate is widget:
                self.focus_position = position
                return True
        return False

    def keypress(self, size, key):
        key = super().keypress(size, key)
        if key != "tab" and key not in BACKTAB:
            return key
        direction = 1 if key == "tab" else -1
        flags = [widget.selectable() for widget, _options in self.contents]
        target = _step(flags, self.focus_position, direction, self._wrap)
        if target is None:
            return key
        self.focus_position = target
        _enter(self.contents[target][0], direction < 0)
        return None


class Card(urwid.WidgetWrap):
    """Panel lying on the page. Its top and bottom edge are half a cell high,
    which is what makes it look like a sheet rather than a block of cells.

    The card brings its own blank line above and below the rows, unless it
    is tight or the terminal is small.
    """

    def __init__(self, rows: list, title: str = "", tight: bool = False):
        margin = [] if tight or compact() else [urwid.Divider()]
        head = [line(("title", title)), urwid.Divider()] if title else margin
        self.pile = TabPile(head + list(rows) + margin, wrap=False)
        body = urwid.AttrMap(self.pile, theme.context("card"))
        top = urwid.AttrMap(urwid.Divider(theme.glyph("lower")), "edge.card")
        bottom = urwid.AttrMap(urwid.Divider(theme.glyph("upper")), "edge.card")
        sheet = TabPile([top, body, bottom], wrap=False)
        # The focus belongs to the rows even if none of them can take it
        # yet: a page may add a button later.
        sheet.focus_position = 1
        super().__init__(sheet)

    def enter(self, last: bool) -> None:
        self.pile.enter(last)

    def focus_on(self, widget: urwid.Widget) -> bool:
        return self.pile.focus_on(widget)

    def pad(self, count: int) -> None:
        """Append count blank lines."""
        if count > 0:
            self.pile.contents.append(
                (urwid.Divider(top=count - 1), self.pile.options("pack")))


def card_row(cards: List[Card], width: int, shares: Optional[List[int]] = None,
             gap: int = 2) -> urwid.Widget:
    """Put cards next to each other, sharing width and all equally high."""
    shares = shares or [1] * len(cards)
    room = width - gap * (len(cards) - 1)
    widths = [room * share // sum(shares) for share in shares]
    widths[-1] += room - sum(widths)
    heights = [card.rows((span,)) for card, span in zip(cards, widths)]
    for card, height in zip(cards, heights):
        card.pad(max(heights) - height)
    return TabColumns([(span, card) for card, span in zip(cards, widths)],
                      dividechars=gap)


def panel(widget: urwid.Widget) -> urwid.Widget:
    """Card around a box widget, e.g. a list that fills the page."""
    body = urwid.AttrMap(widget, theme.context("card"))
    top = urwid.AttrMap(urwid.Divider(theme.glyph("lower")), "edge.card")
    bottom = urwid.AttrMap(urwid.Divider(theme.glyph("upper")), "edge.card")
    return urwid.Pile([("pack", top), body, ("pack", bottom)], focus_item=1)


class FormList(urwid.ListBox):
    """Scrolling list of rows and cards in which Tab walks through the inputs."""

    def __init__(self, rows: list):
        super().__init__(urwid.SimpleFocusListWalker(list(rows)))
        self.focus_first()

    def focus_first(self) -> None:
        for position, widget in enumerate(self.body):
            if widget.selectable():
                self.set_focus(position)
                _enter(widget, False)
                return

    def has_inputs(self) -> bool:
        return any(widget.selectable() for widget in self.body)

    def settle(self) -> None:
        """Make sure the focus is on a row that can take it, if there is one."""
        if self.body and not self.focus.selectable():
            self.focus_first()

    def focus_on(self, widget: urwid.Widget) -> bool:
        """Move the focus to widget, wherever in the cards it sits."""
        for position, row in enumerate(self.body):
            candidates = [row]
            if isinstance(row, urwid.Columns):
                candidates = [column for column, _options in row.contents]
            for index, candidate in enumerate(candidates):
                found = candidate is widget or (
                    hasattr(candidate, "focus_on") and candidate.focus_on(widget))
                if found:
                    self.set_focus(position)
                    if isinstance(row, urwid.Columns):
                        row.focus_position = index
                    return True
        return False

    def keypress(self, size, key):
        key = super().keypress(size, key)
        if key != "tab" and key not in BACKTAB:
            return key
        if not self.body:
            return key
        direction = 1 if key == "tab" else -1
        flags = [widget.selectable() for widget in self.body]
        target = _step(flags, self.focus_position, direction)
        if target is not None:
            self.set_focus(target, "above" if direction > 0 else "below")
            _enter(self.body[target], direction < 0)
        return None


def _inner(widget: urwid.Widget) -> Optional[urwid.Widget]:
    """The widget a decoration or wrapper is drawn around, if any."""
    if hasattr(widget, "original_widget"):
        return widget.original_widget
    if isinstance(widget, urwid.WidgetWrap):
        return widget._w  # pylint: disable=protected-access
    return None


def focus_path(widget: urwid.Widget) -> List[int]:
    """Focus positions of all containers from widget down to the input."""
    path = []
    for _depth in range(64):
        inner = _inner(widget)
        if inner is None:
            try:
                position = widget.focus_position
            except (AttributeError, IndexError):
                break
            path.append(position)
            inner = widget.focus
        if inner is None:
            break
        widget = inner
    return path


def restore_focus(widget: urwid.Widget, path: List[int]) -> None:
    """Put the focus back where focus_path() found it, as far as it fits."""
    path = list(path)
    for _depth in range(64):
        inner = _inner(widget)
        if inner is None:
            if not path or not hasattr(widget, "focus_position"):
                break
            position = path.pop(0)
            try:
                count = len(widget.body if isinstance(widget, urwid.ListBox)
                            else widget.contents)
                target = (widget.body[position] if isinstance(widget, urwid.ListBox)
                          else widget.contents[position][0]) if position < count else None
            except (AttributeError, IndexError, TypeError):
                break
            if target is None or not target.selectable():
                break
            widget.focus_position = position
            inner = widget.focus
        if inner is None:
            break
        widget = inner


class ScrollPane(urwid.WidgetWrap):
    """Shows a position mark next to a list that does not fit the screen."""

    def __init__(self, listbox: urwid.ListBox):
        self.listbox = listbox
        super().__init__(listbox)

    @staticmethod
    def _inner(size):
        return (max(1, size[0] - 1), size[1])

    def render(self, size, focus=False):
        inner = self._inner(size)
        rows = size[1]
        canvas = self.listbox.render(inner, focus)
        ends = self.listbox.ends_visible(inner, focus)
        marks = [" "] * rows
        count = len(self.listbox.body)
        if count and ("top" not in ends or "bottom" not in ends):
            share = self.listbox.focus_position / float(max(1, count - 1))
            marks = [theme.glyph("vline")] * rows
            marks[int(round(share * (rows - 1)))] = theme.glyph("block")
        bar = urwid.Text(("faint", "\n".join(marks))).render((1,))
        return urwid.CanvasJoin([(canvas, None, focus, inner[0]),
                                 (bar, None, False, 1)])

    def keypress(self, size, key):
        return self.listbox.keypress(self._inner(size), key)

    def mouse_event(self, size, event, button, col, row, focus):
        inner = self._inner(size)
        if "press" in event and button in (4, 5):
            # The wheel: three lines per notch.
            for _notch in range(3):
                self.listbox.keypress(inner, "up" if button == 4 else "down")
            return True
        if col >= inner[0]:
            return False
        return self.listbox.mouse_event(inner, event, button, col, row, focus)


class Narrow(urwid.WidgetWrap):
    """Limits a widget to a number of columns, keeping it at the left."""

    def __init__(self, widget: urwid.Widget, width: int):
        self._limit = width
        super().__init__(widget)

    def _inner(self, size):
        return (min(self._limit, size[0]),) + tuple(size[1:])

    def render(self, size, focus=False):
        inner = self._inner(size)
        canvas = urwid.CompositeCanvas(self._w.render(inner, focus))
        if inner[0] < size[0]:
            canvas.pad_trim_left_right(0, size[0] - inner[0])
        return canvas

    def rows(self, size, focus=False):
        return self._w.rows(self._inner(size), focus)

    def keypress(self, size, key):
        return self._w.keypress(self._inner(size), key)

    def get_cursor_coords(self, size):
        return self._w.get_cursor_coords(self._inner(size))

    def get_pref_col(self, size):
        return self._w.get_pref_col(self._inner(size))

    def move_cursor_to_coords(self, size, col, row):
        return self._w.move_cursor_to_coords(self._inner(size), col, row)

    def mouse_event(self, size, event, button, col, row, focus):
        inner = self._inner(size)
        if col >= inner[0]:
            return False
        return self._w.mouse_event(inner, event, button, col, row, focus)


def framed(widget: urwid.Widget, title: str = "") -> urwid.Widget:
    """Dress widget as a dialog: raised, with a colored line on top."""
    rows = [("pack", urwid.AttrMap(urwid.Divider(theme.glyph("upper")), "stripe"))]
    if title:
        rows += [("pack", urwid.Divider()), ("pack", line(("title", title)))]
    rows += [("pack", urwid.Divider()), widget, ("pack", urwid.Divider())]
    return urwid.AttrMap(urwid.Pile(rows, focus_item=len(rows) - 2),
                         theme.context("raised"))
