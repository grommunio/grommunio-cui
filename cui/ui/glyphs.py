# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Own glyphs in the font of the Linux console.

The console draws text only. To show a picture at the resolution of the
screen, the CUI replaces a few glyphs of the console font that nobody misses
and prints them where the picture goes. The font belongs to the virtual
console the CUI runs on, and it gets its glyphs back when the CUI leaves.
"""
import ctypes
import fcntl
from typing import Dict, Iterable, List, Optional, Tuple

_KDFONTOP = 0x4B72
_SET, _GET = 0, 1
_ROWS = 32  # rows the kernel keeps per glyph, whatever the height
_MAX_GLYPHS = 512
# Code points from here on select a glyph by its position in the font.
DIRECT = 0xF000

# Characters a console showing the CUI can do without, the least useful
# first: junctions of single with double lines, halves of the integral sign,
# faces, card suits, planets and notes, odd arrows and signs, frames of
# double lines, and last some signs of arithmetic. Letters of any alphabet
# are not among them, whatever the font uses them for.
_EXPENDABLE = (
    0x2552, 0x2553, 0x2555, 0x2556, 0x2558, 0x2559, 0x255B, 0x255C, 0x255E,
    0x255F, 0x2561, 0x2562, 0x2564, 0x2565, 0x2567, 0x2568, 0x256A, 0x256B,
    0x2320, 0x2321, 0x263A, 0x263B, 0x2665, 0x2666, 0x2663, 0x2660, 0x2642,
    0x2640, 0x266A, 0x266B, 0x263C, 0x2195, 0x203C, 0x25AC, 0x21A8, 0x221F,
    0x2194, 0x2310, 0x00AC, 0x207F, 0x0192, 0x20A7, 0x2302,
    0x2554, 0x2557, 0x255A, 0x255D, 0x2551, 0x2550, 0x2560, 0x2563, 0x2566,
    0x2569, 0x256C,
    0x2261, 0x2265, 0x2264, 0x2248, 0x221E, 0x2229, 0x2219, 0x00F7, 0x00B1,
)


class _FontOp(ctypes.Structure):
    _fields_ = [("op", ctypes.c_uint), ("flags", ctypes.c_uint),
                ("width", ctypes.c_uint), ("height", ctypes.c_uint),
                ("charcount", ctypes.c_uint), ("data", ctypes.c_void_p)]


def free_slots(pairs: Iterable[Tuple[int, int]], count: int) -> List[int]:
    """Return the positions of glyphs nobody will miss, best choice first.

    pairs is the Unicode map of the font as (code point, position). A
    position qualifies if every character shown with it is expendable.
    """
    rank = {code: index for index, code in enumerate(_EXPENDABLE)}
    codes = {}  # type: Dict[int, List[int]]
    for code, slot in pairs:
        codes.setdefault(slot, []).append(code)
    usable = [(min(rank[code] for code in shown), slot)
              for slot, shown in codes.items()
              if slot < min(count, _MAX_GLYPHS)
              and all(code in rank for code in shown)]
    return [slot for _rank, slot in sorted(usable)]


def patched(data: bytes, width: int, glyphs: Dict[int, List[int]]) -> bytearray:
    """Return font data with glyphs put in.

    glyphs maps a position to the rows of its picture, each row a number
    whose bits are the pixels from left to right.
    """
    per_row = (width + 7) // 8
    stride = per_row * _ROWS
    result = bytearray(data)
    for slot, rows in glyphs.items():
        start = slot * stride
        result[start:start + stride] = bytes(stride)
        for number, bits in enumerate(rows[:_ROWS]):
            offset = start + number * per_row
            result[offset:offset + per_row] = (
                bits << (per_row * 8 - width)).to_bytes(per_row, "big")
    return result


class ConsoleFont:
    """The font of one virtual console."""

    def __init__(self, fileno: int):
        self._fileno = fileno
        self.width = 0
        self.height = 0
        self.count = 0
        self._original = b""
        self._glyphs = None  # type: Optional[Dict[int, List[int]]]
        self._ours = b""

    def _read(self) -> Optional[Tuple[int, int, int, bytes]]:
        """Return width, height, number of glyphs and data of the font."""
        buffer = ctypes.create_string_buffer(_MAX_GLYPHS * _ROWS * 4)
        request = _FontOp(_GET, 0, 32, _ROWS, _MAX_GLYPHS,
                          ctypes.cast(buffer, ctypes.c_void_p))
        try:
            fcntl.ioctl(self._fileno, _KDFONTOP, request)
        except (OSError, ValueError, TypeError):
            return None
        if not request.width or not request.charcount:
            return None
        size = request.charcount * _ROWS * ((request.width + 7) // 8)
        return request.width, request.height, request.charcount, buffer.raw[:size]

    def _write(self, data: bytes) -> bool:
        buffer = ctypes.create_string_buffer(data, len(data))
        request = _FontOp(_SET, 0, self.width, self.height, self.count,
                          ctypes.cast(buffer, ctypes.c_void_p))
        try:
            fcntl.ioctl(self._fileno, _KDFONTOP, request)
        except (OSError, ValueError, TypeError):
            return False
        return True

    def load(self) -> bool:
        """Read the font. False if there is none that could be changed."""
        font = self._read()
        if font is None:
            return False
        self.width, self.height, self.count, self._original = font
        return True

    def install(self, glyphs: Dict[int, List[int]]) -> bool:
        """Replace the glyphs at the given positions."""
        self._glyphs = dict(glyphs)
        self._ours = bytes(patched(self._original, self.width, self._glyphs))
        return self._write(self._ours)

    def intact(self) -> bool:
        """False if someone has loaded another font in the meantime."""
        if self._glyphs is None:
            return True
        font = self._read()
        return font is not None and font[3] == self._ours

    def reinstall(self) -> bool:
        """Put our glyphs back after the console was set up anew. False if
        the cells have another size now, so that the pictures do not fit."""
        if self._glyphs is None:
            return False
        font = self._read()
        if font is None:
            return False
        if font[:3] != (self.width, self.height, self.count):
            self._glyphs = None
            return False
        if font[3] != self._ours:
            # What is loaded now is what has to come back in the end.
            self._original = font[3]
            self._ours = bytes(patched(font[3], self.width, self._glyphs))
        return self._write(self._ours)

    def restore(self) -> None:
        """Give the console its own glyphs back."""
        if self._glyphs is not None:
            self._write(self._original)
