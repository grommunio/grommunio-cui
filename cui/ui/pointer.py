# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Mouse on the Linux console.

In a terminal window the terminal reports the mouse and urwid takes it from
there. On the Linux console urwid only knows gpm, which an appliance does not
have. This module reads the input devices of the kernel itself: a mouse
reports movement, the pointing device of a virtual machine or of a remote
management board reports positions. Both end up as a pointer on the screen
and as the mouse events urwid knows.
"""
import fcntl
import glob
import os
import struct
from typing import Callable, Dict, List, Tuple

_EVENT = struct.Struct("llHHi")  # struct input_event
_ABSINFO = struct.Struct("6i")  # struct input_absinfo
_EVIOCGABS = 0x80184540  # _IOR('E', 0x40 + axis, struct input_absinfo)

_EV_SYN, _EV_KEY, _EV_REL, _EV_ABS = 0, 1, 2, 3
_REL_X, _REL_Y, _REL_WHEEL = 0, 1, 8
_ABS_X, _ABS_Y = 0, 1
_BTN_LEFT, _BTN_RIGHT, _BTN_MIDDLE = 0x110, 0x111, 0x112
_BTN_TOOL_FINGER = 0x145
# Kernel button -> number urwid gives it.
_BUTTONS = {_BTN_LEFT: 1, _BTN_MIDDLE: 2, _BTN_RIGHT: 3}
# Steps of a mouse per cell. A cell is twice as high as it is wide.
_STEPS_X = 8.0
_STEPS_Y = 16.0


def console_number(fileno: int) -> int:
    """Number of the virtual console behind fileno; 0 if it is none."""
    try:
        name = os.ttyname(fileno)
    except OSError:
        return 0
    if name.startswith("/dev/tty") and name[8:].isdigit():
        return int(name[8:])
    return 0


def active_console() -> int:
    """Number of the virtual console that is on the screen right now."""
    try:
        with open("/sys/class/tty/tty0/active", "r", encoding="ascii") as handle:
            name = handle.read().strip()
    except OSError:
        return 0
    return int(name[3:]) if name.startswith("tty") and name[3:].isdigit() else 0


def _bits(path: str) -> int:
    """Read a capability bitmap, which sysfs prints as hex words."""
    try:
        with open(path, "r", encoding="ascii") as handle:
            words = handle.read().split()
    except OSError:
        return 0
    size = struct.calcsize("l") * 8
    value = 0
    try:
        for word in words:
            value = (value << size) | int(word, 16)
    except ValueError:
        return 0
    return value


def find_devices() -> Dict[str, str]:
    """Return {device node: "rel" or "abs"} of everything that points."""
    found = {}
    for entry in glob.glob("/sys/class/input/event*"):
        caps = os.path.join(entry, "device", "capabilities")
        keys = _bits(os.path.join(caps, "key"))
        if not (keys >> _BTN_LEFT) & 1:
            continue
        node = "/dev/input/" + os.path.basename(entry)
        if _bits(os.path.join(caps, "abs")) & 3 == 3:
            # A touchpad says where the finger is on the pad, which is no
            # place on the screen.
            if not (keys >> _BTN_TOOL_FINGER) & 1:
                found[node] = "abs"
        elif _bits(os.path.join(caps, "rel")) & 3 == 3:
            found[node] = "rel"
    return found


class _Device:
    """One input device and what it reported since the last sync."""

    def __init__(self, path: str, kind: str, fileno: int):
        self.path = path
        self.kind = kind
        self.fileno = fileno
        self.limits = {}  # type: Dict[int, Tuple[int, int]]
        self.place = {}  # type: Dict[int, int]
        self.moved = False
        self.steps_x = 0
        self.steps_y = 0
        self.wheel = 0
        self.buttons = []  # type: List[Tuple[int, bool]]

    def clear(self) -> None:
        self.moved = False
        self.steps_x = self.steps_y = self.wheel = 0
        self.buttons = []


class Pointer:
    """Turns input events into a pointer position and urwid mouse events.

    size() returns the columns and rows of the screen. emit(event, button,
    col, row) receives presses, releases and turns of the wheel. changed() is
    called when the pointer has to be drawn anew. active() says whether our
    console is the one on screen; while it is not, the devices belong to
    someone else.
    """

    def __init__(self, size: Callable, emit: Callable, changed: Callable,
                 active: Callable = lambda: True):
        self._size = size
        self._emit = emit
        self._changed = changed
        self._active = active
        self._devices = {}  # type: Dict[int, _Device]
        self._x = -1.0
        self._y = -1.0
        self.col = 0
        self.row = 0
        self.visible = False

    def scan(self) -> List[int]:
        """Open devices that are new. Returns their file descriptors."""
        known = {device.path for device in self._devices.values()}
        fresh = []
        for path, kind in sorted(find_devices().items()):
            if path in known:
                continue
            try:
                fileno = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
            device = _Device(path, kind, fileno)
            if kind == "abs" and not self._measure(device):
                os.close(fileno)
                continue
            self._devices[fileno] = device
            fresh.append(fileno)
        return fresh

    @staticmethod
    def _measure(device: _Device) -> bool:
        """Ask a positioning device for the range of its axes."""
        try:
            for axis in (_ABS_X, _ABS_Y):
                info = _ABSINFO.unpack(fcntl.ioctl(
                    device.fileno, _EVIOCGABS + axis, bytes(_ABSINFO.size)))
                if info[2] <= info[1]:
                    return False
                device.limits[axis] = (info[1], info[2])
                device.place[axis] = info[0]
        except (OSError, struct.error):
            return False
        return True

    def forget(self, fileno: int) -> None:
        """Close a device that is gone."""
        if self._devices.pop(fileno, None) is not None:
            try:
                os.close(fileno)
            except OSError:
                pass

    def close(self) -> None:
        for fileno in list(self._devices):
            self.forget(fileno)

    def hide(self) -> None:
        if self.visible:
            self.visible = False
            self._changed()

    def flush(self) -> None:
        """Throw away what piled up while nobody was looking."""
        for fileno, device in list(self._devices.items()):
            try:
                while os.read(fileno, _EVENT.size * 64):
                    pass
            except BlockingIOError:
                pass
            except OSError:
                continue
            device.clear()

    def read(self, fileno: int) -> bool:
        """Take in what the device behind fileno reports. False once it is
        gone; the caller then stops watching it and calls forget()."""
        device = self._devices.get(fileno)
        if device is None:
            return False
        try:
            data = os.read(fileno, _EVENT.size * 64)
        except BlockingIOError:
            return True
        except OSError:
            return False
        if not data:
            return False
        if not self._active():
            device.clear()
            self.hide()
            return True
        for offset in range(0, len(data) - _EVENT.size + 1, _EVENT.size):
            _sec, _usec, kind, code, value = _EVENT.unpack_from(data, offset)
            if kind == _EV_REL:
                if code == _REL_X:
                    device.steps_x += value
                elif code == _REL_Y:
                    device.steps_y += value
                elif code == _REL_WHEEL:
                    device.wheel += value
            elif kind == _EV_ABS:
                if code in device.limits:
                    device.place[code] = value
                    device.moved = True
            elif kind == _EV_KEY:
                if code in _BUTTONS and value in (0, 1):
                    device.buttons.append((_BUTTONS[code], value == 1))
            elif kind == _EV_SYN and code == 0:
                self._sync(device)
        return True

    def _sync(self, device: _Device) -> None:
        """The device has said all there is about one moment in time."""
        cols, rows = self._size()
        if self._x < 0:
            self._x, self._y = cols / 2.0, rows / 2.0
        moved = device.moved or bool(device.steps_x or device.steps_y)
        if device.moved:
            low, high = device.limits[_ABS_X]
            self._x = (device.place[_ABS_X] - low) * cols / float(high - low + 1)
            low, high = device.limits[_ABS_Y]
            self._y = (device.place[_ABS_Y] - low) * rows / float(high - low + 1)
        self._x += device.steps_x / _STEPS_X
        self._y += device.steps_y / _STEPS_Y
        self._x = min(max(self._x, 0.0), cols - 0.01)
        self._y = min(max(self._y, 0.0), rows - 0.01)
        place = (int(self._x), int(self._y))
        shown = self.visible or moved or bool(device.buttons or device.wheel)
        if place != (self.col, self.row) or shown != self.visible:
            self.col, self.row = place
            self.visible = shown
            self._changed()
        for button, pressed in device.buttons:
            if pressed:
                self._emit("mouse press", button, self.col, self.row)
            else:
                self._emit("mouse release", 0, self.col, self.row)
        if device.wheel:
            self._emit("mouse press", 4 if device.wheel > 0 else 5,
                       self.col, self.row)
        device.clear()
