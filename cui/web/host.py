# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Session host: runs the web console's CUI in a pseudo terminal, apart from the server."""
import errno
import fcntl
import json
import os
import pwd
import re
import selectors
import signal
import socket
import struct
import subprocess
import sys
import termios
import time
from typing import Optional

import psutil

# Frames: type (1 byte), length (4 bytes), payload.
# Types 1-4 go from server to host, 11-12 back.
ATTACH = 1    # payload: columns, rows
INPUT = 2
RESIZE = 3    # payload: columns, rows
TERMINATE = 4
OUTPUT = 11
EXITED = 12

_HEAD = struct.Struct("!BI")
_SIZE = struct.Struct("!HH")
MAX_FRAME = 1 << 20
# Bump when the frames change.
VERSION = 1

RING_BYTES = 256 * 1024
# A server this far behind on output is dropped.
MAX_BACKLOG = 4 << 20
# Seconds without a browser until an idle CUI ends.
IDLE_DETACHED = 30 * 60
SOCKET_NAME = "host.sock"
BUSY_NAME = "busy"

# DEC private modes replayed on attach (mouse, paste, alternate screen, cursor).
_MODES = (1, 7, 25, 47, 1000, 1002, 1003, 1005, 1006, 1015, 1047, 1049, 2004)
_MODE_SEQUENCE = re.compile(rb"\x1b\[\?([0-9;]+)([hl])")


def clamp_size(cols: int, rows: int):
    return max(20, min(500, int(cols))), max(10, min(300, int(rows)))


def pack_size(cols: int, rows: int) -> bytes:
    return _SIZE.pack(cols, rows)


def send_frame(sock, kind: int, payload: bytes = b"") -> None:
    sock.sendall(_HEAD.pack(kind, len(payload)) + payload)


class FrameReader:
    """Collects frames from a stream socket."""

    def __init__(self, sock):
        self.sock = sock
        self._buffer = bytearray()

    def feed(self) -> list:
        """Read and return complete frames; EOFError if the peer is gone."""
        data = self.sock.recv(65536)
        if not data:
            raise EOFError()
        self._buffer += data
        return self.take()

    def take(self) -> list:
        frames = []
        while len(self._buffer) >= _HEAD.size:
            kind, length = _HEAD.unpack_from(self._buffer)
            if length > MAX_FRAME:
                raise EOFError()
            if len(self._buffer) < _HEAD.size + length:
                break
            payload = bytes(self._buffer[_HEAD.size:_HEAD.size + length])
            del self._buffer[:_HEAD.size + length]
            frames.append((kind, payload))
        return frames

    def read_frame(self):
        """Block until one frame is there (for the server side)."""
        while True:
            frames = self.take()
            if frames:
                for kind, payload in reversed(frames[1:]):
                    self._buffer[:0] = _HEAD.pack(kind, len(payload)) + payload
                return frames[0]
            data = self.sock.recv(65536)
            if not data:
                raise EOFError()
            self._buffer += data


class _Modes:
    """Follows the DEC private modes the CUI switches in its output."""

    def __init__(self):
        self.state = {}  # type: dict
        self._tail = b""

    def feed(self, data: bytes) -> None:
        # A sequence may be split between two reads.
        text = self._tail + data
        for match in _MODE_SEQUENCE.finditer(text):
            for number in match.group(1).split(b";"):
                if number.isdigit() and int(number) in _MODES:
                    self.state[int(number)] = match.group(2) == b"h"
        cut = text.rfind(b"\x1b")
        self._tail = text[cut:][:32] if cut >= 0 and len(text) - cut < 32 else b""

    def replay(self) -> bytes:
        """Sequences that put a fresh terminal into the same modes."""
        out = []
        # The screen first: the others apply to the screen in use.
        for number in sorted(self.state, key=lambda n: n not in (47, 1047, 1049)):
            out.append("\x1b[?%d%s" % (number, "h" if self.state[number] else "l"))
        return "".join(out).encode("ascii")


def system_locale() -> str:
    """LANG of the system, as the console gets it."""
    try:
        from cui import localetime  # pylint: disable=import-outside-toplevel
        lang = localetime.get_current_locale()
        if lang:
            return lang
    except Exception:  # pylint: disable=broad-except
        pass
    for path in ("/etc/locale.conf", "/etc/default/locale"):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                for line in handle:
                    key, _sep, value = line.strip().partition("=")
                    if key == "LANG" and value:
                        return value.strip("\"'")
        except OSError:
            continue
    return "C.UTF-8"


def is_busy(busy_file: str, cui: int) -> bool:
    """True while the CUI (pid cui) has handed the terminal to a command."""
    if not cui or not os.path.exists(busy_file):
        return False
    try:
        return psutil.Process(cui).is_running()
    except psutil.Error:
        return False


def overrides() -> dict:
    """Test settings of the web console, passed on to the CUI."""
    return {name: value for name, value in os.environ.items()
            if name in ("CUI_WEB_RUN_DIR", "CUI_WEB_STATE_DIR", "CUI_WEB_SHADOW",
                        "CUI_WEB_DEBUG")}


def child_environment(root: str, busy: str) -> dict:
    """A clean environment for the CUI, without the server's (e.g. NOTIFY_SOCKET)."""
    try:
        shell = pwd.getpwuid(0).pw_shell or "/bin/sh"
    except KeyError:
        shell = "/bin/sh"
    lang = system_locale()
    env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": "/root",
        "USER": "root",
        "LOGNAME": "root",
        "SHELL": shell,
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
        "LANG": lang,
        "PYTHONPATH": root,
        "CUI_WEB": "1",
        "CUI_WEB_BUSY": busy,
    }
    env.update(overrides())
    if "utf" not in lang.lower().replace("-", ""):
        # The CUI draws with characters only UTF-8 has.
        env["LC_CTYPE"] = "C.UTF-8"
    return env


class Host:
    """Runs the CUI in a pseudo terminal and relays it to the server."""

    def __init__(self, directory: str, cols: int, rows: int, root: str):
        self.directory = directory
        self.root = root
        self.cols, self.rows = clamp_size(cols, rows)
        self.busy_file = os.path.join(directory, BUSY_NAME)
        self.selector = selectors.DefaultSelector()
        self.ring = bytearray()
        self.modes = _Modes()
        self.client = None  # type: Optional[socket.socket]
        self.reader = None  # type: Optional[FrameReader]
        self.backlog = bytearray()  # output the server has not taken yet
        self.pending = bytearray()  # input the CUI has not taken yet
        self.detached_since = time.monotonic()
        self.child = None  # type: Optional[subprocess.Popen]
        self.master = -1
        self.listener = None  # type: Optional[socket.socket]
        self.socket_inode = 0
        self.status = None  # type: Optional[int]
        self.stop_requested = False

    def start(self) -> None:
        master, slave = os.openpty()
        self._set_size(slave)
        try:
            # Backspace in prompts removes whole UTF-8 characters.
            attributes = termios.tcgetattr(slave)
            attributes[0] |= getattr(termios, "IUTF8", 0)
            termios.tcsetattr(slave, termios.TCSANOW, attributes)
        except termios.error:
            pass
        self.child = subprocess.Popen(
            [sys.executable, "-s", "-m", "cui.web.child"],
            stdin=slave, stdout=slave, stderr=slave, cwd=self.root,
            env=child_environment(self.root, self.busy_file),
            start_new_session=True, close_fds=True)
        os.close(slave)
        os.set_blocking(master, False)
        self.master = master
        self.selector.register(master, selectors.EVENT_READ, self._from_cui)
        path = os.path.join(self.directory, SOCKET_NAME)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o077)
        try:
            listener.bind(path)
        finally:
            os.umask(old_umask)
        self.socket_inode = os.stat(path).st_ino
        listener.listen(4)
        self.listener = listener
        self.selector.register(listener, selectors.EVENT_READ, self._accept)

    def _set_size(self, fileno: int) -> None:
        fcntl.ioctl(fileno, termios.TIOCSWINSZ,
                    struct.pack("HHHH", self.rows, self.cols, 0, 0))

    def run(self) -> int:
        signal.signal(signal.SIGTERM, self._stop)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        signal.signal(signal.SIGPIPE, signal.SIG_IGN)
        while self.status is None:
            for key, events in self.selector.select(timeout=1.0):
                key.data(events)
            if self.stop_requested:
                self.terminate(True)
            self._check_child()
            self._check_idle()
        self._report_exit()
        self._cleanup()
        return 0

    def _stop(self, _signum, _frame) -> None:
        self.stop_requested = True

    def _check_child(self) -> None:
        if self.child is not None and self.child.poll() is not None \
                and self.status is None:
            # Drain what the CUI wrote last.
            self._from_cui(selectors.EVENT_READ)
            self.status = self.child.returncode

    def _check_idle(self) -> None:
        if self.client is not None or self.status is not None:
            return
        if self.busy():
            self.detached_since = time.monotonic()
        elif time.monotonic() - self.detached_since > IDLE_DETACHED:
            self.terminate(False)

    def busy(self) -> bool:
        return self.child is not None and is_busy(self.busy_file, self.child.pid)

    def _from_cui(self, _events) -> None:
        while True:
            try:
                data = os.read(self.master, 65536)
            except BlockingIOError:
                return
            except OSError as exc:
                # EIO: nobody has the terminal open any more.
                if exc.errno == errno.EIO:
                    self._unwatch_master()
                    return
                raise
            if not data:
                self._unwatch_master()
                return
            self.modes.feed(data)
            self.ring += data
            if len(self.ring) > RING_BYTES:
                # Cut at an escape sequence, not inside one or a UTF-8 character.
                cut = self.ring.find(b"\x1b", len(self.ring) - RING_BYTES)
                del self.ring[:cut if cut >= 0 else len(self.ring) - RING_BYTES]
            self._to_client(OUTPUT, data)

    def _unwatch_master(self) -> None:
        try:
            self.selector.unregister(self.master)
        except (KeyError, ValueError):
            pass

    def _to_cui(self, data: bytes) -> None:
        self.pending += data
        self._flush_input(selectors.EVENT_WRITE)

    def _flush_input(self, _events) -> None:
        while self.pending:
            try:
                written = os.write(self.master, self.pending[:4096])
            except BlockingIOError:
                break
            except OSError:
                self.pending.clear()
                break
            del self.pending[:written]
        try:
            if self.pending:
                self.selector.modify(self.master, selectors.EVENT_READ
                                     | selectors.EVENT_WRITE, self._master_ready)
            else:
                self.selector.modify(self.master, selectors.EVENT_READ, self._from_cui)
        except (KeyError, ValueError):
            pass
        if len(self.pending) > MAX_FRAME:
            # The CUI does not read its input.
            self.pending.clear()

    def _master_ready(self, events) -> None:
        if events & selectors.EVENT_READ:
            self._from_cui(events)
        if events & selectors.EVENT_WRITE:
            self._flush_input(events)

    def _accept(self, _events) -> None:
        try:
            sock, _address = self.listener.accept()
        except OSError:
            return
        # A restarted server, or another browser.
        self._drop_client()
        sock.setblocking(False)
        self.client = sock
        self.reader = FrameReader(sock)
        self.selector.register(sock, selectors.EVENT_READ, self._client_ready)

    def _drop_client(self) -> None:
        if self.client is None:
            return
        try:
            self.selector.unregister(self.client)
        except (KeyError, ValueError):
            pass
        self.client.close()
        self.client = None
        self.reader = None
        self.backlog.clear()
        self.detached_since = time.monotonic()

    def _client_ready(self, events) -> None:
        if events & selectors.EVENT_WRITE:
            self._flush_output()
        if events & selectors.EVENT_READ and self.client is not None:
            self._from_client(events)

    def _from_client(self, _events) -> None:
        try:
            frames = self.reader.feed()
        except BlockingIOError:
            return
        except (EOFError, OSError):
            self._drop_client()
            return
        for kind, payload in frames:
            if kind == ATTACH:
                self._attach(payload)
            elif kind == INPUT:
                self._to_cui(payload)
            elif kind == RESIZE and len(payload) == _SIZE.size:
                self._resize(*_SIZE.unpack(payload))
            elif kind == TERMINATE:
                # Logout: unless forced, a running command is left to finish.
                self.terminate(payload == b"force")

    def _attach(self, payload: bytes) -> None:
        if len(payload) == _SIZE.size:
            self._resize(*_SIZE.unpack(payload), redraw=False)
        # The CUI redraws on SIGWINCH; a command would not, so replay its last output.
        if os.path.exists(self.busy_file):
            self._to_client(OUTPUT, self.modes.replay() + bytes(self.ring))
        else:
            self._to_client(OUTPUT, self.modes.replay() + b"\x1b[H\x1b[2J")
        self._redraw()

    def _resize(self, cols: int, rows: int, redraw: bool = True) -> None:
        cols, rows = clamp_size(cols, rows)
        if (cols, rows) != (self.cols, self.rows):
            self.cols, self.rows = cols, rows
            # Sends SIGWINCH, too.
            self._set_size(self.master)
        elif redraw:
            self._redraw()

    def _redraw(self) -> None:
        """SIGWINCH makes urwid forget what it has drawn and draw it all."""
        try:
            os.killpg(os.tcgetpgrp(self.master), signal.SIGWINCH)
        except OSError:
            pass

    def _to_client(self, kind: int, payload: bytes) -> None:
        """Queue a frame for the server; never waits for it."""
        if self.client is None:
            return
        self.backlog += _HEAD.pack(kind, len(payload)) + payload
        if len(self.backlog) > MAX_BACKLOG:
            # The browser will attach again and get the screen anew.
            self._drop_client()
            return
        self._flush_output()

    def _flush_output(self) -> None:
        while self.backlog and self.client is not None:
            try:
                sent = self.client.send(self.backlog[:262144])
            except BlockingIOError:
                break
            except OSError:
                self._drop_client()
                return
            del self.backlog[:sent]
        if self.client is None:
            return
        wanted = selectors.EVENT_READ | (selectors.EVENT_WRITE if self.backlog else 0)
        try:
            self.selector.modify(self.client, wanted, self._client_ready)
        except (KeyError, ValueError):
            pass

    def terminate(self, force: bool) -> None:
        """End the CUI. Unless force, only if no command runs in it."""
        if self.child is None or self.child.poll() is not None:
            return
        if self.busy() and not force:
            return
        try:
            # SIGHUP for what the CUI started, as when a terminal is closed.
            os.kill(self.child.pid, signal.SIGTERM)
            os.killpg(self.child.pid, signal.SIGHUP)
        except OSError:
            pass
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.child.poll() is None:
            time.sleep(0.1)
        if self.child.poll() is None:
            try:
                os.killpg(self.child.pid, signal.SIGKILL)
            except OSError:
                pass
            self.child.wait()

    def _report_exit(self) -> None:
        self._to_client(EXITED, str(self.status).encode())
        # Give the server a moment to take the rest.
        deadline = time.monotonic() + 5
        while self.backlog and self.client is not None and time.monotonic() < deadline:
            self.client.setblocking(True)
            self.client.settimeout(max(0.1, deadline - time.monotonic()))
            try:
                sent = self.client.send(self.backlog[:262144])
            except OSError:
                break
            del self.backlog[:sent]

    def _cleanup(self) -> None:
        """Remove only this host's files; another host may now own the directory."""
        info = os.path.join(self.directory, "host.json")
        try:
            with open(info, "r", encoding="utf-8") as handle:
                ours = json.load(handle).get("pid") == os.getpid()
        except (OSError, ValueError, AttributeError):
            ours = False
        path = os.path.join(self.directory, SOCKET_NAME)
        try:
            if os.stat(path).st_ino == self.socket_inode:
                os.unlink(path)
        except OSError:
            pass
        if ours:
            for name in ("host.json", BUSY_NAME):
                try:
                    os.unlink(os.path.join(self.directory, name))
                except OSError:
                    pass
            try:
                os.rmdir(self.directory)
            except OSError:
                pass


def main(argv) -> int:
    """Entry point: host --dir DIR --cols N --rows N."""
    options = dict(zip(argv[::2], argv[1::2]))
    directory = options["--dir"]
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.connect(os.path.join(directory, SOCKET_NAME))
        # Another host is running.
        return 1
    except OSError:
        try:
            os.unlink(os.path.join(directory, SOCKET_NAME))
        except OSError:
            pass
    finally:
        probe.close()
    # Not the server's 077: other services read what the setup writes.
    os.umask(0o022)
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    host = Host(directory, int(options.get("--cols", 120)),
                int(options.get("--rows", 40)), root)
    host.start()
    info = os.path.join(directory, "host.json")
    with open(info + ".tmp", "w", encoding="utf-8") as handle:
        json.dump({"pid": os.getpid(), "cui": host.child.pid, "version": VERSION}, handle)
    os.replace(info + ".tmp", info)
    return host.run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
