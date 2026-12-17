# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Application shell: screen, layout, navigation and dialogs."""
import os
import signal
import sys
import syslog
import threading
import time
import traceback
from typing import Callable, Optional, Tuple

import urwid

from cui import localetime, status, util, webconsole
from cui.ui import chrome, dialogs, glyphs, logo, pages, pointer, widgets
from cui.ui import theme as themes
from cui.ui.pages import base

try:
    from urwid.display import raw as raw_display
except ImportError:  # urwid < 2.4
    from urwid import raw_display

_ = util.init_localization()

# The size of a serial terminal; a VGA text console has one more row.
MIN_COLS = 80
MIN_ROWS = 24
# Positions in the row of columns that makes up the screen.
_SIDEBAR = 1
_CONTENT = 3
_NO_SIGNAL_KEYS = ("undefined",) * 5


class _Loop(urwid.MainLoop):
    """Main loop that reports failures of input handlers instead of dying,
    and lets the application see the input and update itself before a
    redraw."""

    def __init__(self, before_draw: Callable, on_input: Callable,
                 on_error: Callable, *args, **kwargs):
        self._before_draw = before_draw
        self._on_input = on_input
        self._on_error = on_error
        super().__init__(*args, **kwargs)

    def draw_screen(self):
        self._before_draw()
        super().draw_screen()

    # Set when a key has run a command.
    resumed = False

    def process_input(self, keys):
        try:
            self._on_input(keys)
            handled = False
            self.resumed = False
            for key in keys:
                handled = super().process_input([key]) or handled
                if self.resumed:
                    # Drop the keys typed along with it.
                    break
            return handled
        except urwid.ExitMainLoop:
            raise
        except Exception as exc:  # pylint: disable=broad-except
            # On the console a crash means a restart and a new login.
            self._on_error(exc)
            return True


def _char_at(canvas, col: int, row: int) -> str:
    """The character canvas shows at col, row."""
    for number, line in enumerate(canvas.content()):
        if number < row:
            continue
        column = 0
        for _attr, _charset, segment in line:
            if isinstance(segment, bytes):
                segment = segment.decode("utf-8", "replace")
            for char in segment:
                width = urwid.calc_width(char, 0, 1)
                if column <= col < column + width:
                    # Half of a wide character cannot stand alone.
                    return char if width == 1 else " "
                column += width
        break
    return " "


def _with_pointer(canvas, col: int, row: int):
    """Return canvas with the cell at col, row drawn as the mouse pointer."""
    cell = urwid.CompositeCanvas(urwid.Text(
        (themes.POINTER, _char_at(canvas, col, row)), wrap="clip").render((1,)))
    return urwid.CanvasOverlay(cell, canvas, col, row)


class _Guard(urwid.WidgetWrap):
    """Topmost widget. Replaces the UI with a notice when the terminal is too
    small, and draws the pointer of the console mouse."""

    mouse = None  # type: Optional[pointer.Pointer]

    def render(self, size, focus=False):
        if size[0] >= MIN_COLS and size[1] >= MIN_ROWS:
            canvas = super().render(size, focus)
        else:
            notice = urwid.Text(_("The terminal is too small."), align="center")
            canvas = urwid.AttrMap(urwid.Filler(notice),
                                   themes.context("page")).render(size)
        spot = self.mouse
        if spot is None or not spot.visible \
                or spot.col >= size[0] or spot.row >= size[1]:
            return canvas
        return _with_pointer(canvas, spot.col, spot.row)

    def moved(self) -> None:
        """The pointer is somewhere else now."""
        self._invalidate()

    def keypress(self, size, key):
        if size[0] < MIN_COLS or size[1] < MIN_ROWS:
            # The UI is hidden, so only F10 and Ctrl-L work.
            return key if key in ("f10", "ctrl l") else None
        return super().keypress(size, key)

    def mouse_event(self, size, event, button, col, row, focus):
        if size[0] < MIN_COLS or size[1] < MIN_ROWS:
            return True
        return super().mouse_event(size, event, button, col, row, focus)


class _Content(urwid.WidgetWrap):
    """Content area. Offers keys its page did not use to the application."""

    def __init__(self, app, widget):
        self._app = app
        super().__init__(widget)

    def selectable(self):
        return True

    def keypress(self, size, key):
        key = super().keypress(size, key)
        if key is None:
            return None
        return self._app.content_key(_plain(key))

    def mouse_event(self, size, event, button, col, row, focus):
        forward = getattr(self._w, "mouse_event", None)
        handled = bool(forward and forward(size, event, button, col, row, focus))
        # A click has moved the keyboard here; undo that if the page has
        # nothing to operate.
        self._app.settle_focus()
        return handled


def _plain(key: str) -> str:
    """Two quick presses of Esc reach us as one "meta esc"."""
    return "esc" if key == "meta esc" else key


def _focus_leaf(widget: urwid.Widget) -> urwid.Widget:
    """Follow the focus down to the innermost widget."""
    for _depth in range(48):
        if hasattr(widget, "original_widget"):
            inner = widget.original_widget
        elif isinstance(widget, urwid.WidgetWrap):
            inner = widget._w  # pylint: disable=protected-access
        else:
            inner = getattr(widget, "focus", None)
        if inner is None or inner is widget:
            break
        widget = inner
    return widget


def _gap(width: int) -> tuple:
    return (width, urwid.SolidFill(" "))


class App:
    """The console user interface."""

    def __init__(self, debug: bool = False):
        self.debug = debug
        self.is_root = os.geteuid() == 0
        # Started by systemd on a console rather than from a shell.
        self.is_service = os.getppid() == 1
        # In the web console, whose login counts as root's.
        self.web = webconsole.in_web_session()
        # Set when Ctrl-C reaches a command started with suspend().
        self.interrupted = False
        self.otp = webconsole.Shown()
        self.lockable = self._lockable()
        self.locked = self.lockable
        self.page = None  # type: Optional[base.Page]
        self._modals = []  # type: list
        self._toast_alarm = None
        self._signal_keys = None
        self._exit_pipe = None
        self._final_action = None
        self._error_dialog = None
        self._compact = None
        self._size_class = None
        self._drawn_size = None
        self._modal_size = None
        self.theme = themes.Theme.detect()
        themes.set_active(self.theme)
        util.limit_to_font(self.theme.charset)
        self.font = None  # type: Optional[glyphs.ConsoleFont]
        self.art = None  # type: Optional[list]
        self._art_rows = 0  # rows the terminal needs for the logo
        self._pictures = {}  # type: dict
        self.screen = raw_display.Screen()
        self.screen.set_terminal_properties(colors=self.theme.colors)
        self.root = urwid.WidgetPlaceholder(urwid.SolidFill(" "))
        self.guard = _Guard(self.root)
        self.mouse = None  # type: Optional[pointer.Pointer]
        self._watches = {}  # type: dict
        self._ticks = 0
        self.loop = _Loop(
            self._before_draw, self._input_seen, self.report, self.guard,
            self.theme.palette(), screen=self.screen, handle_mouse=True,
            unhandled_input=self._unhandled)
        widgets.set_error_handler(self.report)
        self._prepare_art()
        self._build()

    # --- construction -------------------------------------------------------

    def _lockable(self) -> bool:
        """On the console the UI is the only thing between a passer-by and
        root, so it asks for the password once one has been set."""
        return self.is_service and util.check_if_password_is_set("root")

    def _tier(self) -> Tuple[bool, bool]:
        """Size class of the terminal: whether it is small, which means a
        narrow sidebar and tight spacing, and whether the sidebar has the
        lines to spare for the logo made of our own glyphs."""
        cols, rows = self.size()
        small = cols < 110 or rows < 34
        return small, self.art is not None and not small and rows >= self._art_rows

    def _prepare_art(self) -> None:
        """See whether the terminal can show the logo at the resolution of
        the screen. The Linux console can, with glyphs of our own in its
        font; they are put there when the UI starts."""
        if self.theme.mode != "vt":
            return
        try:
            fileno = sys.stdout.fileno()
        except (OSError, ValueError):
            return
        if not pointer.console_number(fileno):
            return
        if self._tier()[0]:
            # A small console shows the name alone; leave its font alone.
            return
        font = glyphs.ConsoleFont(fileno)
        pairs = themes.console_unimap(fileno)
        if not pairs or not font.load():
            return
        slots = glyphs.free_slots(pairs, font.count)
        # The larger the logo, the more glyphs and lines of the sidebar it
        # takes; the sidebar needs 32 lines for everything else.
        for zoom in (3, 2):
            cells = logo.compose(font.width, font.height, zoom)
            needed = len(cells or ()) + 32
            if cells is None or self.size()[1] < needed:
                continue
            pictures = sorted({cell for line in cells for cell in line
                               if logo.plain(cell, font.width) is None})
            if len(pictures) <= len(slots):
                break
        else:
            return
        self._art_rows = needed
        place = dict(zip(pictures, slots))
        style = themes.logo_style(logo.ROLE, themes.CTX)
        block = self.theme.glyph("block")
        art = []
        for line in cells:
            markup = []
            for cell in line:
                whole = logo.plain(cell, font.width)
                if whole is None:
                    markup.append((style, chr(glyphs.DIRECT + place[cell])))
                else:
                    markup.append((style, block) if whole else " ")
            art.append(markup)
        self.font = font
        self.art = art
        self._pictures = {slot: list(cell) for cell, slot in place.items()}

    def _drop_art(self) -> None:
        """Go on without the logo made of our own glyphs."""
        self.font = None
        self.art = None
        focus = self.columns.focus_position
        self._build(self.page.key if self.page is not None else "")
        if focus == _CONTENT:
            self.focus_content()

    def _check_font(self) -> None:
        """Put our glyphs back if the console got its font loaded anew."""
        if self.font is not None and not self.font.intact() \
                and not self.font.reinstall():
            self._drop_art()

    def _build(self, select: str = "") -> None:
        """Create all widgets. Called again after a change of language or of
        the size class of the terminal."""
        self._size_class = self._tier()
        self._compact = self._size_class[0]
        widgets.set_compact(self._compact)
        margin = 1 if self._compact else 2
        self._side_width = 26 if self._compact else 34
        self._left = margin + self._side_width + margin + (0 if self._compact else 2)
        self.groups = pages.create(self)
        self._pages = {page.key: page
                       for _label, group in self.groups for page in group}
        self.hints = chrome.Hints(self.press)
        self.sidebar = chrome.Sidebar(
            self.groups, self._selected, self._opened, self._compact,
            self.art if self._size_class[1] else None)
        self.content = urwid.WidgetPlaceholder(urwid.SolidFill(" "))
        self.columns = urwid.Columns([
            _gap(margin),
            (self._side_width, self.sidebar),
            _gap(self._left - margin - self._side_width),
            _Content(self, self.content),
            _gap(1),
        ], focus_column=_SIDEBAR)
        # On a small terminal the hints need the whole line.
        foot = urwid.Columns(
            [_gap(margin + 3 if self._compact else self._left), self.hints, _gap(1)],
            box_columns=[0, 2])
        self.frame = urwid.AttrMap(
            urwid.Pile([self.columns, ("pack", foot)]), themes.context("page"))
        self._restack()
        self.page = None
        first = self.groups[0][1][0]
        self.sidebar.select(select if select in self._pages else first.key)
        self._update_status()

    def size(self) -> Tuple[int, int]:
        """Columns and rows of the terminal."""
        return self.screen.get_cols_rows()

    def content_width(self) -> int:
        """Columns a page has for its rows."""
        return max(20, self.size()[0] - self._left - 2)

    # --- running ------------------------------------------------------------

    def start(self) -> None:
        """Run the UI until the user leaves it."""
        self._signal_keys = self.screen.tty_signal_keys()
        self.screen.tty_signal_keys(*_NO_SIGNAL_KEYS)
        self._exit_pipe = self.loop.watch_pipe(self._exit_requested)
        for signum in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(signum, self._on_signal)
        # Must happen before the first draw: a framebuffer console paints
        # with the colors in effect at that moment and does not repaint.
        self._write(self.theme.vt_sequence())
        self.loop.set_alarm_in(1, self._tick)
        self._start_mouse()
        if self.font is not None and not self.font.install(self._pictures):
            self._drop_art()
        try:
            self.loop.run()
        finally:
            self._stop_mouse()
            if self.font is not None:
                self.font.restore()
            self.screen.tty_signal_keys(*self._signal_keys)
            self._write(self.theme.vt_reset_sequence())
        if self._final_action is not None:
            self._write("\033[0m\033[2J\033[H")
            self._final_action()

    # --- mouse on the console -----------------------------------------------

    def _start_mouse(self) -> None:
        """Offer the mouse on the Linux console. In a terminal window urwid
        gets it from the terminal, on the console only from gpm."""
        if self.theme.mode != "vt" or os.path.exists("/dev/gpmctl"):
            return
        number = pointer.console_number(sys.stdin.fileno())
        if not number:
            return
        self.mouse = pointer.Pointer(
            self.size, self._mouse_event, self.guard.moved,
            lambda: pointer.active_console() == number)
        self.guard.mouse = self.mouse
        self._watch_mouse()

    def _watch_mouse(self) -> None:
        """Listen to pointing devices that were not there before."""
        for fileno in self.mouse.scan():
            self._watches[fileno] = self.loop.watch_file(
                fileno, lambda fileno=fileno: self._mouse_input(fileno))

    def _mouse_input(self, fileno: int) -> None:
        try:
            alive = self.mouse.read(fileno)
        except urwid.ExitMainLoop:
            raise
        except Exception as exc:  # pylint: disable=broad-except
            self.report(exc)
            return
        if not alive:
            handle = self._watches.pop(fileno, None)
            if handle is not None:
                self.loop.remove_watch_file(handle)
            self.mouse.forget(fileno)

    def _mouse_event(self, event: str, button: int, col: int, row: int) -> None:
        self.loop.process_input([(event, button, col, row)])

    def _stop_mouse(self) -> None:
        if self.mouse is None:
            return
        for handle in self._watches.values():
            self.loop.remove_watch_file(handle)
        self._watches = {}
        self.mouse.close()
        self.mouse = self.guard.mouse = None

    def _input_seen(self, keys: list) -> None:
        # Whoever types has no use for the pointer.
        if self.mouse is not None and any(isinstance(key, str) for key in keys):
            self.mouse.hide()

    def _on_signal(self, _signum, _frame) -> None:
        # Leave through the main loop so that the console gets its colors
        # back before the process ends.
        if self._exit_pipe is not None:
            os.write(self._exit_pipe, b"x")

    @staticmethod
    def _exit_requested(_data):
        raise urwid.ExitMainLoop()

    @staticmethod
    def quit() -> None:
        raise urwid.ExitMainLoop()

    @staticmethod
    def _write(text: str) -> None:
        """Send raw control sequences to the terminal."""
        if not text:
            return
        try:
            os.write(sys.stdout.fileno(), text.encode())
        except (OSError, ValueError):
            pass

    def suspend(self, action: Callable) -> None:
        """Leave the UI, run action on the plain terminal, and come back."""
        # Tells the web console that a command runs.
        busy = os.environ.get("CUI_WEB_BUSY") if self.web else None
        if busy:
            try:
                with open(busy, "w", encoding="ascii"):
                    pass
            except OSError:
                busy = None
        try:
            self._suspended(action)
        finally:
            if busy:
                try:
                    os.unlink(busy)
                except OSError:
                    pass

    def _suspended(self, action: Callable) -> None:
        self.loop.stop()
        self.screen.tty_signal_keys(*self._signal_keys)
        if self.font is not None:
            self.font.restore()
        self._write(self.theme.vt_reset_sequence() + "\033[0m\033[2J\033[H")
        # Keeps subprocess from killing the command; it would inherit SIG_IGN.
        self.interrupted = False

        def note(_signum, _frame):
            self.interrupted = True

        previous = {}
        for signum in (signal.SIGINT, signal.SIGQUIT):
            previous[signum] = signal.signal(signum, note)
        try:
            action()
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
            self.screen.tty_signal_keys(*_NO_SIGNAL_KEYS)
            self._write(self.theme.vt_sequence())
            if self.font is not None and not self.font.reinstall():
                self.font = None
                self.art = None
                self._build(self.page.key if self.page is not None else "")
            self.loop.start()
            # urwid misses a resize while it is stopped.
            self.loop.screen_size = self.screen.get_cols_rows()
            self.loop.resumed = True
            self._drawn_size = None
            self.screen.clear()
            if self.mouse is not None:
                # Clicks made in the meantime were not meant for us.
                self.mouse.flush()
                self.mouse.hide()

    def leave(self, action: Callable) -> None:
        """End the UI for good, then run action, e.g. a reboot."""
        self._final_action = action
        raise urwid.ExitMainLoop()

    def _tick(self, _loop=None, _data=None) -> None:
        self._ticks += 1
        try:
            widgets.call(self._update_status)
            if self.page is not None:
                widgets.call(self.page.tick)
            if self._ticks % 5 == 0:
                if self.mouse is not None:
                    widgets.call(self._watch_mouse)
                widgets.call(self._check_font)
                widgets.call(self._check_password)
        finally:
            self.loop.set_alarm_in(1, self._tick)

    def _check_password(self) -> None:
        """Lock the console once root has got a password, e.g. in the web console."""
        if self.is_service and not self.lockable and not self._modals \
                and util.check_if_password_is_set("root"):
            self.lock()

    def _update_status(self) -> None:
        """Refresh the machine's name, address and clock in the sidebar."""
        dot = self.theme.glyph("dot")
        if self.locked:
            state = [("warn", dot + " "), ("soft", _("locked"))]
        elif not self.is_root:
            state = [("warn", dot + " "), ("soft", _("read-only"))]
        else:
            state = [("good", dot + " "), ("soft", "root")]
        found = status.addresses()
        self.sidebar.update(status.hostname(), found[0][0] if found else "",
                            state, time.strftime("%H:%M"))

    def _before_draw(self) -> None:
        size = self.size()
        if size != self._drawn_size and not self._modals:
            resized = self._drawn_size is not None
            self._drawn_size = size
            self._modal_size = None
            if self._size_class != self._tier():
                # Across a line between the roomy and the tight layouts.
                focus = self.columns.focus_position
                self._build(self.page.key if self.page is not None else "")
                if focus == _CONTENT:
                    self.focus_content()
            elif resized and self.page is not None and self.page.adaptive:
                self.page.reload()
        elif size != self._drawn_size and size != self._modal_size:
            # urwid 2.x fails to draw widgets that no longer fit.
            self._modal_size = size
            if self._drawn_size is not None and self.page is not None and self.page.adaptive:
                self.page.reload()
            self._restack()
        self.hints.set_hints(self._hints())

    def _hints(self) -> list:
        if self._modals:
            return self._modals[-1].hints()
        glyph = self.theme.glyph
        if self.columns.focus_position == _SIDEBAR:
            hints = [(glyph("up") + glyph("down"), _("Select")),
                     ("Enter", _("Open"))]
        else:
            hints = (self.page.hints() if self.page else None) \
                or [("Tab", _("Next")), ("Enter", _("Confirm"))]
            hints = hints + [("Esc", _("Back"))]
        if self.locked and self.is_root:
            hints.append(("F2", _("Login")))
        if not self.web:
            # A browser has its own keyboard layout.
            hints.append(("F5", _("Keyboard")))
        if len(self.theme.names()) > 1:
            hints.append(("F1", _("Color")))
        if not self.is_service:
            hints.append(("F10", _("Exit")))
        elif self.lockable and not self.locked:
            hints.append(("F10", _("Log out")))
        return hints

    # --- navigation ---------------------------------------------------------

    def _selected(self, page: base.Page) -> None:
        """The highlight in the sidebar moved to page."""
        self.show_page(page)

    def _opened(self) -> None:
        """The user wants to work with the highlighted page."""
        if self.page is not None and self.page.protected and self.locked \
                and self.is_root:
            self.login()
            return
        self.focus_content()

    def show_page(self, page: base.Page, focus: bool = False) -> None:
        """Build page and put it into the content area."""
        if self.page is not None and self.page is not page:
            widgets.call(self.page.leave)
        self.page = page
        if page.protected and not self.is_root:
            widget = self._notice(page, _(
                "This page needs root privileges. Start grommunio-cui as root."))
        elif page.protected and self.locked:
            widget = self._notice(
                page, _("Log in to view and change these settings."),
                widgets.Button(_("Login"), self.login, "primary"))
        else:
            widget = widgets.call(page.widget)
            if widget is None:
                widget = self._notice(page, _("This page could not be displayed."))
        self.content.original_widget = widget
        if focus:
            self.focus_content()

    def _notice(self, page: base.Page, text: str,
                button: Optional[widgets.Button] = None) -> urwid.Widget:
        rows = [widgets.line(text)]
        if button is not None:
            rows += [urwid.Divider(), widgets.buttons(button)]
        page.form = widgets.FormList(page.heading() + [widgets.Card(rows)])
        return base.frame(page.form)

    def goto(self, key: str) -> None:
        """Open the page called key as if chosen in the sidebar."""
        if key in self._pages:
            self.sidebar.select(key)
            self._opened()

    def focus_content(self) -> None:
        """Hand the keyboard to the page, if there is anything to do there."""
        if self.page is None:
            return
        if self.page.has_inputs() or not self._content_fits():
            if self.page.form is not None:
                self.page.form.settle()
            self.columns.focus_position = _CONTENT

    def settle_focus(self) -> None:
        """Take the keyboard back to the sidebar if the page cannot use it."""
        if self.columns.focus_position == _CONTENT and self.page is not None \
                and not self.page.has_inputs() and self._content_fits():
            self.focus_sidebar()

    def press(self, key: str) -> None:
        """Act as if key had been typed."""
        key = self.loop.widget.keypress(self.size(), key)
        if key is not None:
            self._unhandled(key)

    def _content_fits(self) -> bool:
        """False if the page is longer than the screen and needs scrolling."""
        form = self.page.form if self.page is not None else None
        if form is None:
            return True
        size = (self.content_width(), max(1, self.size()[1] - 1))
        return set(form.ends_visible(size)) == {"top", "bottom"}

    def focus_sidebar(self) -> None:
        self.columns.focus_position = _SIDEBAR

    def content_key(self, key: str) -> Optional[str]:
        """Handle a key that no widget of the content area used."""
        page = self.page
        if page is not None:
            key = widgets.call(page.keypress, key)
            if key is None:
                return None
        if key == "esc":
            if page is None or not widgets.call(page.escape):
                self.focus_sidebar()
            return None
        if key == "left":
            # At the start of a text input "left" has nowhere to go; it must
            # not throw the user out of the form.
            if not isinstance(_focus_leaf(self.content), urwid.Edit):
                self.focus_sidebar()
            return None
        if key == "right":
            return None
        return key

    def _unhandled(self, key) -> bool:
        if not isinstance(key, str):
            return False
        key = _plain(key)
        if self._modals:
            if key == "esc":
                self._modals[-1].cancel()
            return True
        if key == "f1":
            self.cycle_theme()
        elif key == "f2" and self.locked and self.is_root:
            self.login()
        elif key == "f5" and not self.web:
            self.pick_keymap()
        elif key == "f10":
            if not self.is_service:
                self.quit()
            self.lock()
        elif key in ("l", "L"):
            # Where earlier versions told operators to look for help.
            self.goto("logs")
        elif key == "ctrl l":
            self.screen.clear()
        else:
            return False
        return True

    # --- dialogs and feedback -----------------------------------------------

    def _restack(self) -> None:
        widget = self.frame
        cols, rows = self.size()
        for dialog in self._modals:
            height = dialog.height
            if isinstance(height, int):
                height = min(height, max(5, rows - 2))
            widget = urwid.Overlay(
                dialog.widget, widget, "center",
                min(dialog.width, max(20, cols - 4)), "middle", height)
        self.root.original_widget = widget

    def has_modals(self) -> bool:
        return bool(self._modals)

    def open_modal(self, dialog: dialogs.Dialog) -> None:
        self._modals.append(dialog)
        self._restack()

    def close_modal(self, dialog: dialogs.Dialog) -> None:
        if dialog in self._modals:
            self._modals.remove(dialog)
            self._restack()

    def confirm(self, title: str, text, action: str, on_confirm: Callable,
                danger: bool = False) -> None:
        self.open_modal(dialogs.Confirm(self, title, text, action, on_confirm, danger))

    def fail(self, title: str, text: str) -> None:
        """Report a failed operation; the user has to acknowledge it."""
        self.open_modal(dialogs.Message(self, title, ("bad", text)))

    def notify(self, text: str, kind: str = "good") -> None:
        """Show a short notification next to the key hints."""
        self.hints.set_toast(text, kind)
        if self._toast_alarm is not None:
            self.loop.remove_alarm(self._toast_alarm)
        self._toast_alarm = self.loop.set_alarm_in(6, self._clear_toast)

    def _clear_toast(self, _loop=None, _data=None) -> None:
        self._toast_alarm = None
        self.hints.set_toast("")

    def report(self, exc: Exception) -> None:
        """Log an unexpected error and tell the user about it."""
        for line in traceback.format_exception(type(exc), exc, exc.__traceback__):
            for part in line.rstrip().splitlines():
                syslog.syslog(syslog.LOG_ERR, part)
        if self.debug:
            raise exc
        # A handler that fails on every key or tick must not pile up dialogs.
        if self._error_dialog not in self._modals:
            self._error_dialog = dialogs.Message(
                self, _("Unexpected error"),
                ("bad", "%s: %s" % (type(exc).__name__, exc)))
            self.open_modal(self._error_dialog)

    def background(self, func: Callable, on_done: Callable) -> None:
        """Run func in a thread; pass (result, error) to on_done in the UI."""
        outcome = {}

        def finished(_data):
            widgets.call(on_done, outcome.get("value"), outcome.get("error"))
            self.loop.draw_screen()
            return False

        pipe = self.loop.watch_pipe(finished)

        def worker():
            try:
                outcome["value"] = func()
            except Exception as exc:  # pylint: disable=broad-except
                outcome["error"] = exc
            os.write(pipe, b"x")
            os.close(pipe)

        threading.Thread(target=worker, daemon=True).start()

    def run_task(self, text: str, func: Callable, on_done: Callable) -> None:
        """Like background(), with a busy dialog on top of the UI.

        func is called with a function that replaces the dialog's text.
        """
        busy = dialogs.Busy(self, text)
        note = {}
        self.open_modal(busy)

        def spin(_loop=None, _data=None):
            if busy not in self._modals:
                return
            if "text" in note:
                busy.set_text(note.pop("text"))
            busy.advance()
            self.loop.set_alarm_in(0.08, spin)

        def done(value, error):
            self.close_modal(busy)
            on_done(value, error)

        self.loop.set_alarm_in(0.08, spin)
        self.background(lambda: func(lambda new: note.__setitem__("text", new)), done)

    # --- session ------------------------------------------------------------

    def login(self, on_success: Optional[Callable] = None) -> None:
        """Ask for credentials, then unlock the protected pages."""
        def unlocked():
            self.locked = False
            self._update_status()
            if on_success is not None:
                on_success()
            elif self.page is not None:
                self.show_page(self.page, focus=True)

        self.open_modal(dialogs.Login(self, unlocked))

    def refresh_lockable(self) -> None:
        """Look again whether there is a password to lock the console with."""
        self.lockable = self._lockable()

    def lock(self) -> None:
        """Log out: protected pages ask for the password again."""
        self.refresh_lockable()
        if not self.lockable or self.locked:
            return
        self.locked = True
        self._build()
        self.notify(_("Logged out."))

    def cycle_theme(self) -> None:
        """Switch to the next color set."""
        if len(self.theme.names()) < 2:
            return
        self.theme.name = self.theme.next_name()
        self.screen.register_palette(self.theme.palette())
        self._write(self.theme.vt_sequence())
        self.screen.clear()

    def pick_keymap(self, on_changed: Optional[Callable] = None) -> None:
        """Let the user choose the console keyboard layout.

        Works without logging in: a wrong layout may be the very reason the
        password cannot be typed.
        """
        keymaps = localetime.list_keymaps()
        if not keymaps:
            self.fail(_("Keyboard configuration"),
                      _("Could not enumerate keymaps (is localectl installed?)."))
            return

        def chosen(keymap):
            def done(ok, error):
                # Loading a keymap makes systemd set up the console anew.
                self._check_font()
                self.screen.clear()
                if error is not None or not ok:
                    self.fail(_("Keyboard configuration"),
                              _("Failed to set the keyboard layout."))
                    return
                self.notify(_("Keyboard layout set to %s.") % keymap)
                if on_changed is not None:
                    on_changed()

            self.run_task(_("Setting keyboard layout"),
                          lambda _progress: util.set_kbdlayout(keymap), done)

        self.open_modal(dialogs.Picker(
            self, _("Select keyboard layout"), keymaps,
            util.get_current_kbdlayout(), chosen))

    def set_language(self, lang: str) -> None:
        """Change the system language and switch the UI over to it."""
        def done(ok, error):
            if error is not None or not ok:
                self.fail(_("Language configuration"),
                          _("Failed to set the system language."))
                return
            util.adopt_locale(lang)
            self._build(self.page.key if self.page is not None else "")
            self.focus_content()
            self.screen.clear()
            self.notify(_("System language set to %s.") % lang)

        self.run_task(_("Setting system language"),
                      lambda _progress: localetime.set_locale(lang), done)
