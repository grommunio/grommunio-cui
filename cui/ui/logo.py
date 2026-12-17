# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""The grommunio logo at the resolution of the screen.

On the Linux console the logo is put together from glyphs of our own, see
glyphs. A character cell has two colors, the logo has three: the blue shards,
the grey ones and the gap between them. Where a blue and a grey shard meet in
one cell, that cannot be drawn without bending the shapes. So the logo is
drawn in a single color on the surface below it, and the grey shards get
their tone from a fine pattern instead: every other pixel of them is left
out, which the eye reads as a darker area.
"""
from typing import List, Optional, Tuple

# The artwork: the shards of the official logo, taken from the SVG of the
# brand. Each shard is the polygon of its fill there, B for a blue and G for
# a grey one, in the units of that file. The original draws an outline along
# every edge that reaches _OUTLINE beyond the fill and is part of the shard.
# Shards that face each other are all equally far apart.
_SHARDS = (
    ("G", ((157.82, 8.53), (114.07, 28.3), (130.85, 56.14), (157.82, 9.42))),
    ("G", ((43.5, 33.37), (46.45, 0.95), (2.28, 0.95))),
    ("B", ((44.43, 72.67), (70.19, 75.63), (49.88, 52.79))),
    ("B", ((41.98, 44.63), (0.95, 12.36), (34.76, 70.92))),
    ("B", ((53.08, 36.16), (101.28, 22.64), (96.6, 0.95), (56.27, 0.95))),
    ("B", ((99.17, 33.4), (56.42, 45.39), (83.67, 76.04))),
    ("B", ((110.54, 19.16), (150.83, 0.95), (106.62, 0.95))),
    ("B", ((94.63, 74.53), (123.55, 68.79), (125.26, 65.84), (108.13, 37.42))),
    ("G", ((77.21, 86.3), (41.25, 82.17), (74.09, 139.05))),
    ("B", ((86.84, 89.29), (84, 137.29), (102.17, 105.82))),
    ("B", ((95.59, 84.33), (107.29, 96.95), (117.03, 80.07))),
)
_OUTLINE = 0.95
# Size of the logo with its outlines.
_WIDTH = 158.77
_HEIGHT = 140.0

# Color role the logo is drawn in.
ROLE = "accent"

# A cell is the picture of one character: a number per pixel row, its bits
# being the pixels from left to right.
Cell = Tuple[int, ...]


def _inside(polygon: tuple, x: float, y: float) -> bool:
    """True if the point lies within the convex polygon."""
    side = 0
    for index, (to_x, to_y) in enumerate(polygon):
        from_x, from_y = polygon[index - 1]
        cross = (to_x - from_x) * (y - from_y) - (to_y - from_y) * (x - from_x)
        if cross > 1e-9:
            if side < 0:
                return False
            side = 1
        elif cross < -1e-9:
            if side > 0:
                return False
            side = -1
    return True


def _covers(polygon: tuple, x: float, y: float) -> bool:
    """True if the point lies in the polygon or on the outline around it."""
    if _inside(polygon, x, y):
        return True
    for index, (to_x, to_y) in enumerate(polygon):
        from_x, from_y = polygon[index - 1]
        along_x, along_y = to_x - from_x, to_y - from_y
        part = ((x - from_x) * along_x + (y - from_y) * along_y) \
            / (along_x * along_x + along_y * along_y)
        part = min(1.0, max(0.0, part))
        off_x, off_y = x - from_x - part * along_x, y - from_y - part * along_y
        if off_x * off_x + off_y * off_y <= _OUTLINE * _OUTLINE:
            return True
    return False


def _draw(pixels: int) -> List[str]:
    """Return the artwork, pixels wide, as rows of tones."""
    scale = pixels / _WIDTH
    height = int(_HEIGHT * scale) + 1
    rows = [["."] * pixels for _row in range(height)]
    for tone, polygon in _SHARDS:
        across = [x for x, _y in polygon]
        down = [y for _x, y in polygon]
        for y in range(max(0, int((min(down) - _OUTLINE) * scale)),
                       min(height, int((max(down) + _OUTLINE) * scale) + 1)):
            for x in range(max(0, int((min(across) - _OUTLINE) * scale)),
                           min(pixels, int((max(across) + _OUTLINE) * scale) + 1)):
                if _covers(polygon, (x + 0.5) / scale, (y + 0.5) / scale):
                    rows[y][x] = tone
    return ["".join(row) for row in rows]


def _bitmap(pixels: int) -> List[str]:
    """Return the artwork as rows of 1 for a pixel drawn and 0 for none.

    The blue shards are solid, the grey ones a chequerboard.
    """
    return ["".join(
        "1" if tone == "B" or (tone == "G" and (x + y) % 2 == 0) else "0"
        for x, tone in enumerate(row)) for y, row in enumerate(_draw(pixels))]


def _enlarged(cell: Cell, factor: int) -> Cell:
    """The cell with every pixel factor times as wide and as high."""
    if factor == 1:
        return cell
    wide = []
    for bits in cell:
        line = int("".join(digit * factor for digit in bin(bits)[2:]), 2)
        wide += [line] * factor
    return tuple(wide)


def plain(cell: Cell, width: int) -> Optional[bool]:
    """True for a cell that is all drawn, False for an empty one, None for
    one that needs a glyph of its own."""
    if not any(cell):
        return False
    if all(bits == (1 << width) - 1 for bits in cell):
        return True
    return None


def compose(width: int, height: int, zoom: int = 3) -> Optional[List[List[Cell]]]:
    """Lay the logo out in character cells of width x height pixels.

    The logo is four cells wide per step of zoom. Returns the rows of
    cells, or None if the cells have a shape the artwork was not made for.
    """
    if width not in (8, 16) or height % (width // 8):
        return None
    # A font of twice the size is for a screen of twice the resolution. It
    # gets the very same picture, pixel for pixel, twice as large.
    factor = width // 8
    width, height = width // factor, height // factor
    if not 3 * width <= 2 * height <= 4 * width + width // 2:
        return None
    art = _bitmap(4 * zoom * width)
    cols = -(-len(art[0]) // width)
    rows = -(-len(art) // height)
    blank = "0" * (cols * width)
    best = None
    # Where the artwork sits in its cells decides how many glyphs it takes,
    # and a font has only so many to spare. Take the place that needs fewest.
    for left in range(0, cols * width - len(art[0]) + 1):
        for top in range(0, rows * height - len(art) + 1):
            canvas = [blank] * top + [
                "0" * left + row + "0" * (cols * width - left - len(row))
                for row in art]
            canvas += [blank] * (rows * height - len(canvas))
            cells = [tuple(int(canvas[y][col * width:(col + 1) * width], 2)
                           for y in range(row * height, (row + 1) * height))
                     for row in range(rows) for col in range(cols)]
            glyphs = len({cell for cell in cells if plain(cell, width) is None})
            if best is None or glyphs < best[0]:
                best = (glyphs, cells)
    if best is None:
        return None
    cells = [_enlarged(cell, factor) for cell in best[1]]
    return [cells[row * cols:(row + 1) * cols] for row in range(rows)]
