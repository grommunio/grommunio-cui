# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Colors and glyphs of the console user interface.

The UI is painted with sixteen color roles. Their order equals the sixteen
color slots of a terminal. Backgrounds only use the first eight roles, which
is what every Linux console can display; the other eight are text colors.

Depending on the terminal one of these color modes is used:

    vt     Linux console. The slots are redefined to the exact theme colors.
    true   24-bit color terminal.
    256    256-color terminal, nearest colors from the fixed palette.
    basic  The terminal's own sixteen colors.
    mono   No colors at all.

Everything is drawn on one of three surfaces: the page background, a card
lying on it, or a raised area on top (a dialog, the selected row). A style
such as "muted" exists once per surface, registered as "muted@card" and so
on. Widgets name the plain style and the container they sit in maps it to its
surface, see context(); a plain name that reaches the screen has no colors.
"""
import ctypes
import fcntl
import glob
import os
import sys
from typing import Dict, List, Optional, Set, Tuple

import urwid

ROLES = (
    "bg", "danger", "good", "warn", "surface", "raised", "accent", "text",
    "muted", "danger_hi", "good_hi", "warn_hi", "faint", "soft",
    "accent_hi", "bright",
)

# urwid names of the sixteen terminal colors, in slot order.
_SLOTS = (
    "black", "dark red", "dark green", "brown", "dark blue", "dark magenta",
    "dark cyan", "light gray", "dark gray", "light red", "light green",
    "yellow", "light blue", "light magenta", "light cyan", "white",
)

# Role to color when the terminal's own palette has to be used as it is.
_BASIC = {
    "bg": "black", "danger": "dark red", "good": "dark green",
    "warn": "brown", "surface": "black", "raised": "dark blue",
    "accent": "dark cyan", "text": "light gray", "muted": "light gray",
    "danger_hi": "light red", "good_hi": "light green", "warn_hi": "yellow",
    "faint": "dark blue", "soft": "light gray", "accent_hi": "light cyan",
    "bright": "white",
}

# A console that cannot show the bright text colors gets these instead.
_NO_BRIGHT = {
    "muted": "text", "danger_hi": "danger", "good_hi": "good",
    "warn_hi": "warn", "faint": "raised", "soft": "text",
    "accent_hi": "accent", "bright": "text",
}

# Theme name -> role -> (24-bit color, index into the 256-color palette).
THEMES = {
    "dark": {
        "bg": ("#0a1220", 233), "danger": ("#d8423c", 167),
        "good": ("#2ea66f", 35), "warn": ("#d9a02f", 172),
        "surface": ("#131e33", 235), "raised": ("#1f2f4d", 237),
        "accent": ("#009fe3", 38), "text": ("#cdd6e4", 253),
        "muted": ("#7c8fb0", 103), "danger_hi": ("#ff7b72", 203),
        "good_hi": ("#56d39a", 78), "warn_hi": ("#f5c04f", 221),
        "faint": ("#34486c", 60), "soft": ("#a9b8d0", 146),
        "accent_hi": ("#5cc8ff", 81), "bright": ("#ffffff", 231),
    },
    "light": {
        "bg": ("#e9eef6", 254), "danger": ("#c62f2a", 160),
        "good": ("#1f8a57", 29), "warn": ("#b7791f", 136),
        "surface": ("#ffffff", 231), "raised": ("#d5e0f0", 252),
        "accent": ("#007fc0", 32), "text": ("#1b2840", 236),
        "muted": ("#5d6f8f", 60), "danger_hi": ("#b3261e", 124),
        "good_hi": ("#17794b", 28), "warn_hi": ("#92600f", 94),
        "faint": ("#b4c2d8", 146), "soft": ("#3a4a66", 59),
        "accent_hi": ("#0369a1", 25), "bright": ("#050b14", 232),
    },
}

# Surface name -> background role of that surface.
SURFACES = {"page": "bg", "card": "surface", "raised": "raised"}

_BOLD = "bold"
_FOCUS = "standout"
CTX = "ctx"  # stands for the background of the surface a style is used on
POINTER = "pointer"  # style of the cell under the console mouse

# Style name -> (foreground role, background role, bold?, monochrome attribute)
STYLES = {
    # Text.
    "hidden": (CTX, CTX, False, None),
    "body": ("text", CTX, False, None),
    "muted": ("muted", CTX, False, None),
    "faint": ("faint", CTX, False, None),
    "soft": ("soft", CTX, False, None),
    "title": ("bright", CTX, True, _BOLD),
    "accent": ("accent_hi", CTX, False, None),
    "good": ("good_hi", CTX, False, None),
    "warn": ("warn_hi", CTX, False, _BOLD),
    "bad": ("danger_hi", CTX, False, _BOLD),
    # The mark in front of the name where the logo cannot be shown.
    "brand": ("accent", CTX, False, None),
    # Half-cell edges of the areas lying on a surface.
    "edge.card": ("surface", CTX, False, None),
    "edge.sel": ("raised", CTX, False, None),
    "edge.plain": ("raised", CTX, False, None),
    "edge.danger": ("danger", CTX, False, None),
    "edge.focus": ("accent", CTX, False, None),
    # Buttons. The accent color is where the keyboard is, here as with the
    # mark of rows and inputs; the main action of a form shows it in its
    # label until it gets the focus.
    "btn.plain": ("text", "raised", False, None),
    "btn.primary": ("accent_hi", "raised", True, _BOLD),
    "btn.danger": ("danger_hi", "raised", False, None),
    "btn.focus": ("bg", "accent", True, _FOCUS),
    "btn.danger.focus": ("bright", "danger", True, _FOCUS),
    # Inputs: sunk into the surface, lifted while they have the focus.
    "input": ("text", "bg", False, "underline"),
    "input.mark": ("bg", "bg", False, None),
    "input.focus": ("bright", "raised", False, _FOCUS),
    "input.focus.mark": ("accent", "raised", False, None),
    # Check boxes and radio buttons: a small sunk box, filled when set.
    "tick": ("bg", "accent", True, _BOLD),
    "tick.edge": ("accent", CTX, False, None),
    "tick.off": ("muted", "bg", False, None),
    "tick.off.edge": ("bg", CTX, False, None),
    # The row that has the focus.
    "sel": ("bright", "raised", True, _FOCUS),
    "sel.mark": ("accent", "raised", False, None),
    "sel.mark.idle": ("muted", "raised", False, None),
    # Meters.
    "bar": ("accent", CTX, False, None),
    "bar.track": ("raised", CTX, False, None),
    # Top line of a dialog.
    "stripe": ("accent", CTX, False, None),
}

def can_back(role: str) -> bool:
    """True if role can be the background of a cell."""
    return role == CTX or role in ROLES[:8]


def logo_style(text_role: str, back_role: str) -> str:
    """Name of the style of a cell of the logo."""
    return "logo.%s.%s" % (text_role, back_role)


# Roles the logo is drawn in, see logo. A cell combines one of them with
# another one or with the surface below.
LOGO_ROLES = ("accent",)
for _text in LOGO_ROLES:
    for _back in (CTX,) + LOGO_ROLES:
        if _text != _back and can_back(_back):
            STYLES[logo_style(_text, _back)] = (_text, _back, False, None)

# Where a surface needs another color than the table above says.
_OVERRIDES = {
    "raised": {
        "edge.sel": ("surface", CTX), "edge.plain": ("surface", CTX),
        "btn.plain": ("text", "surface"), "btn.danger": ("danger_hi", "surface"),
        "btn.primary": ("accent_hi", "surface"),
        "input.focus": ("bright", "surface"),
        "input.focus.mark": ("accent", "surface"),
        "sel": ("bright", "surface"), "sel.mark": ("accent", "surface"),
        "sel.mark.idle": ("muted", "surface"),
        "bar.track": ("surface", CTX),
    },
    "page": {
        "input": ("text", "surface"), "input.mark": ("surface", "surface"),
        "tick.off": ("muted", "surface"), "tick.off.edge": ("surface", CTX),
    },
}

# With the terminal's own colors page and card are both black; inputs then
# need another background to be seen at all.
_BASIC_INPUT = {
    "input": ("text", "raised"), "input.mark": ("raised", "raised"),
    "tick.off": ("text", "raised"), "tick.off.edge": ("raised", CTX),
}

# Glyph name -> (Unicode terminal, Linux console, plain ASCII).
# The console column sticks to code page 437, which is what console fonts
# reliably carry. The half blocks are the same everywhere on purpose: they
# give panels and buttons their soft edges, and the UI looks the same on the
# console and in a terminal window.
_GLYPHS = {
    "dot": ("\u25a0", "\u25a0", "*"),
    "sep": ("\u00b7", "\u00b7", "."),
    "hline": ("\u2500", "\u2500", "-"),
    "vline": ("\u2502", "\u2502", "|"),
    "up": ("\u2191", "\u2191", "^"),
    "down": ("\u2193", "\u2193", "v"),
    "left": ("\u2190", "\u2190", "<"),
    "right": ("\u2192", "\u2192", ">"),
    "block": ("\u2588", "\u2588", "#"),
    "track": ("\u2588", "\u2588", "."),
    "upper": ("\u2580", "\u2580", " "),
    "lower": ("\u2584", "\u2584", " "),
    "lhalf": ("\u258c", "\u258c", " "),
    "rhalf": ("\u2590", "\u2590", " "),
    "more": ("\u00bb", "\u00bb", ">"),
    "radio": ("\u2022", "\u2022", "*"),
    "tick": ("\u221a", "\u221a", "x"),
    "box.l": ("\u2590", "\u2590", "["),
    "box.r": ("\u258c", "\u258c", "]"),
    "brand": ("\u25bc", "\u25bc", "v"),
    "ellipsis": ("\u2026", "...", "..."),
}

_GIO_UNIMAP = 0x4B66


class _UniPair(ctypes.Structure):
    _fields_ = [("unicode", ctypes.c_ushort), ("fontpos", ctypes.c_ushort)]


class _UniMapDesc(ctypes.Structure):
    _fields_ = [("entry_ct", ctypes.c_ushort),
                ("entries", ctypes.POINTER(_UniPair))]


def console_unimap(fileno: int) -> Optional[List[Tuple[int, int]]]:
    """Return the Unicode map of the console font as (code point, position
    of the glyph); None if fileno is no console."""
    count = 16384
    pairs = (_UniPair * count)()
    desc = _UniMapDesc(count, pairs)
    try:
        fcntl.ioctl(fileno, _GIO_UNIMAP, desc)
    except (OSError, ValueError, TypeError):
        return None
    return [(pairs[i].unicode, pairs[i].fontpos)
            for i in range(min(desc.entry_ct, count))]


def _console_font(fileno: int) -> Tuple[Optional[Set[int]], bool]:
    """Return the code points the console font maps (None if unknown) and
    whether the font has more than 256 glyphs."""
    pairs = console_unimap(fileno)
    if pairs is None:
        return None, False
    return ({code for code, _slot in pairs},
            any(slot > 255 for _code, slot in pairs))


def _vga_text_console() -> bool:
    """True on the VGA text console, as opposed to a framebuffer console."""
    for path in glob.glob("/sys/class/vtconsole/vtcon*/name"):
        try:
            with open(path, "r", encoding="ascii") as handle:
                name = handle.read()
            with open(os.path.join(os.path.dirname(path), "bind"), "r",
                      encoding="ascii") as handle:
                bound = handle.read().strip() == "1"
        except OSError:
            continue
        if bound and "VGA" in name:
            return True
    return False


def _supports_true_color() -> bool:
    """24-bit colors need urwid 2.1 or newer."""
    try:
        urwid.AttrSpec("#123456", "#654321", 2 ** 24)
        return True
    except Exception:  # pylint: disable=broad-except
        return False


def _detect_mode(environ) -> str:
    forced = environ.get("CUI_COLORS", "")
    if forced in ("vt", "true", "256", "basic", "mono"):
        return forced
    term = environ.get("TERM", "")
    if term == "linux":
        return "vt"
    if environ.get("COLORTERM", "") in ("truecolor", "24bit") or term.endswith("-direct"):
        return "true"
    if "256color" in term or term in ("xterm-kitty", "alacritty", "foot"):
        return "256"
    if term in ("", "dumb", "vt100", "vt102", "vt220"):
        return "mono"
    return "basic"


def styled(style: str, surface: str) -> str:
    """Name of style as registered for surface."""
    return "%s@%s" % (style, surface)


def context(surface: str) -> Dict[Optional[str], str]:
    """Attribute map that moves plain styles onto surface."""
    mapping = {name: styled(name, surface) for name in STYLES}
    mapping[None] = mapping["body"]
    return mapping


class Theme:
    """Color mode, color set and glyph set in use."""

    def __init__(self, mode: str = "basic", name: str = "dark", level: int = 0,
                 charset: Optional[Set[int]] = None, bright: bool = True):
        if mode == "true" and not _supports_true_color():
            mode = "256"
        self.mode = mode
        self.name = name if name in THEMES else "dark"
        self._level = level
        self._charset = charset
        self._bright = bright

    @classmethod
    def detect(cls, environ=None, fileno: Optional[int] = None) -> "Theme":
        """Build the theme that fits the terminal we run on."""
        environ = os.environ if environ is None else environ
        mode = _detect_mode(environ)
        charset = None
        bright = True
        if mode == "vt":
            level = 1
            if fileno is None:
                fileno = sys.stdout.fileno()
            charset, big_font = _console_font(fileno)
            # The VGA text console spends the brightness bit on the second
            # half of a 512 glyph font.
            bright = not (big_font and _vga_text_console())
        elif mode == "mono":
            level = 2
        else:
            level = 0
        return cls(mode, "dark", level, charset, bright)

    @property
    def charset(self) -> Optional[Set[int]]:
        """The code points the console font has; None if any can be shown."""
        return self._charset

    @property
    def colors(self) -> int:
        """Number of colors to announce to urwid."""
        return {"true": 2 ** 24, "256": 256, "mono": 1}.get(self.mode, 16)

    def names(self) -> List[str]:
        """Selectable color sets. Without palette control there is just one."""
        if self.mode in ("vt", "true", "256"):
            return sorted(THEMES)
        return ["dark"]

    def next_name(self) -> str:
        names = self.names()
        return names[(names.index(self.name) + 1) % len(names)] \
            if self.name in names else names[0]

    def glyph(self, name: str) -> str:
        """Return the glyph called name in the best form the terminal has."""
        variants = _GLYPHS[name]
        choice = variants[self._level]
        if self._level == 1 and self._charset is not None \
                and any(ord(char) not in self._charset for char in choice):
            return variants[2]
        return choice

    def _color(self, role: str) -> Tuple[str, str]:
        """Return (16-color name, high-color spec) for role."""
        if not self._bright:
            role = _NO_BRIGHT.get(role, role)
        rgb, index = THEMES[self.name][role]
        if self.mode == "vt":
            return _SLOTS[ROLES.index(role)], ""
        if self.mode == "true":
            return _BASIC[role], rgb
        if self.mode == "256":
            return _BASIC[role], "h%d" % index
        return _BASIC[role], ""

    def _entry(self, name: str, fg_role: str, bg_role: str, bold: bool,
               mono: Optional[str]) -> tuple:
        """One line of the urwid palette."""
        fg_basic, fg_high = self._color(fg_role)
        bg_basic, bg_high = self._color(bg_role)
        # On the Linux console bold is the bright color slot, which the role
        # already selects. Elsewhere it is a heavier typeface.
        if bold and self.mode != "vt":
            fg_basic += ",bold"
            if fg_high:
                fg_high += ",bold"
        if fg_high:
            return (name, fg_basic, bg_basic, mono, fg_high, bg_high)
        return (name, fg_basic, bg_basic, mono)

    def palette(self) -> List[tuple]:
        """Return the urwid palette for the current mode and color set."""
        # The pointer of the console mouse lies on top of everything.
        entries = [self._entry(POINTER, "bg", "text", False, _FOCUS)]
        for surface, back in SURFACES.items():
            overrides = _OVERRIDES.get(surface, {})
            for style, (fg_role, bg_role, bold, mono) in STYLES.items():
                fg_role, bg_role = overrides.get(style, (fg_role, bg_role))
                if self.mode == "basic":
                    fg_role, bg_role = _BASIC_INPUT.get(style, (fg_role, bg_role))
                if bg_role == CTX:
                    bg_role = back
                if fg_role == CTX:
                    fg_role = back
                entries.append(self._entry(
                    styled(style, surface), fg_role, bg_role, bold, mono))
        return entries

    def vt_sequence(self) -> str:
        """Escape sequence that loads the color set into the Linux console."""
        if self.mode != "vt":
            return ""
        colors = THEMES[self.name]
        return "".join("\033]P%x%s" % (slot, colors[role][0][1:])
                       for slot, role in enumerate(ROLES))

    def vt_reset_sequence(self) -> str:
        """Escape sequence that restores the console's default colors."""
        return "\033]R" if self.mode == "vt" else ""


_ACTIVE = Theme()


def set_active(theme: Theme) -> None:
    """Make theme the one glyph() refers to."""
    global _ACTIVE  # pylint: disable=global-statement
    _ACTIVE = theme


def active() -> Theme:
    return _ACTIVE


def glyph(name: str) -> str:
    """Return a glyph of the active theme."""
    return _ACTIVE.glyph(name)
