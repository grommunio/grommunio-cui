# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""WebSocket server side (RFC 6455), without extensions and subprotocols."""
import base64
import hashlib
import select
import socket
import struct
import threading
import time

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

CONT = 0x0
TEXT = 0x1
BINARY = 0x2
CLOSE = 0x8
PING = 0x9
PONG = 0xA

# Close codes.
NORMAL = 1000
GOING_AWAY = 1001
PROTOCOL_ERROR = 1002
BAD_DATA = 1007
TOO_BIG = 1009


class Closed(Exception):
    """The connection is gone or was closed by the peer."""


class ProtocolError(Exception):
    """The peer broke the protocol."""

    def __init__(self, code: int, reason: str = ""):
        super().__init__(reason)
        self.code = code


def valid_key(key: str) -> bool:
    """True if key is a well-formed Sec-WebSocket-Key."""
    try:
        return len(base64.b64decode(key.encode("ascii"), validate=True)) == 16
    except (ValueError, UnicodeError):
        return False


def accept_key(key: str) -> str:
    """The Sec-WebSocket-Accept value answering key."""
    digest = hashlib.sha1((key + _GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def _unmask(payload: bytes, mask: bytes) -> bytes:
    if not payload:
        return payload
    # XOR as integers, faster than byte by byte.
    length = len(payload)
    key = int.from_bytes((mask * (length // 4 + 1))[:length], "big")
    return (int.from_bytes(payload, "big") ^ key).to_bytes(length, "big")


class Connection:
    """One WebSocket connection: recv() from one thread, send() from any."""

    def __init__(self, sock, max_message: int = 65536):
        self._sock = sock
        self._max = max_message
        # OpenSSL allows one thread at a time in a connection.
        self._lock = threading.Lock()
        self._buffer = bytearray()
        self._closing = False
        self._aborted = False
        self.last_seen = time.monotonic()
        # Start of the send in progress, else None.
        self.sending_since = None

    def _fill(self) -> None:
        """Wait for more data and add it to the buffer."""
        while True:
            if self._aborted:
                raise Closed()
            # Data OpenSSL has decrypted already is invisible to select().
            pending = self._sock.pending() if hasattr(self._sock, "pending") else 0
            if not pending:
                try:
                    ready = select.select([self._sock], [], [], 1.0)[0]
                except (OSError, ValueError) as exc:
                    raise Closed() from exc
                if not ready:
                    continue
            with self._lock:
                try:
                    data = self._sock.recv(65536)
                except (OSError, ValueError) as exc:
                    raise Closed() from exc
            if not data:
                raise Closed()
            self._buffer += data
            return

    def _read(self, count: int) -> bytes:
        while len(self._buffer) < count:
            self._fill()
        data = bytes(self._buffer[:count])
        del self._buffer[:count]
        return data

    def _frame(self):
        """Read one frame: (fin, opcode, payload)."""
        first, second = self._read(2)
        fin = bool(first & 0x80)
        if first & 0x70:
            raise ProtocolError(PROTOCOL_ERROR, "reserved bits set")
        opcode = first & 0x0F
        if not second & 0x80:
            raise ProtocolError(PROTOCOL_ERROR, "frame not masked")
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read(8))[0]
        if opcode >= CLOSE:
            if not fin or length > 125:
                raise ProtocolError(PROTOCOL_ERROR, "bad control frame")
        elif length > self._max:
            raise ProtocolError(TOO_BIG, "message too big")
        mask = self._read(4)
        payload = _unmask(self._read(length), mask)
        self.last_seen = time.monotonic()
        return fin, opcode, payload

    def recv(self):
        """The next message as (TEXT or BINARY, payload); answers pings."""
        message = None
        kind = None
        while True:
            fin, opcode, payload = self._frame()
            if opcode == PING:
                self.send(PONG, payload)
                continue
            if opcode == PONG:
                continue
            if opcode == CLOSE:
                code = NORMAL
                if len(payload) >= 2:
                    code = struct.unpack("!H", payload[:2])[0]
                self.close(code if 1000 <= code < 5000 else NORMAL)
                raise Closed()
            if opcode in (TEXT, BINARY):
                if message is not None:
                    raise ProtocolError(PROTOCOL_ERROR, "expected continuation")
                message = bytearray(payload)
                kind = opcode
            elif opcode == CONT:
                if message is None:
                    raise ProtocolError(PROTOCOL_ERROR, "unexpected continuation")
                message += payload
            else:
                raise ProtocolError(PROTOCOL_ERROR, "unknown opcode")
            if len(message) > self._max:
                raise ProtocolError(TOO_BIG, "message too big")
            if fin:
                data = bytes(message)
                if kind == TEXT:
                    try:
                        data.decode("utf-8")
                    except UnicodeDecodeError:
                        raise ProtocolError(BAD_DATA, "invalid UTF-8") from None
                return kind, data

    def send(self, opcode: int, payload: bytes = b"") -> None:
        """Send one unfragmented frame. Raises Closed if that fails."""
        length = len(payload)
        if length < 126:
            head = struct.pack("!BB", 0x80 | opcode, length)
        elif length < 1 << 16:
            head = struct.pack("!BBH", 0x80 | opcode, 126, length)
        else:
            head = struct.pack("!BBQ", 0x80 | opcode, 127, length)
        with self._lock:
            if self._closing and opcode != CLOSE:
                raise Closed()
            self.sending_since = time.monotonic()
            try:
                self._sock.sendall(head + payload)
            except (OSError, ValueError) as exc:
                raise Closed() from exc
            finally:
                self.sending_since = None

    def send_text(self, text: str) -> None:
        self.send(TEXT, text.encode("utf-8"))

    def send_binary(self, data: bytes) -> None:
        self.send(BINARY, data)

    def try_ping(self) -> None:
        """Ping unless a send is under way: the watchdog must not block here."""
        if not self._lock.acquire(blocking=False):
            return
        try:
            if self._closing:
                return
            self.sending_since = time.monotonic()
            self._sock.sendall(struct.pack("!BB", 0x80 | PING, 0))
        except (OSError, ValueError):
            pass
        finally:
            self.sending_since = None
            self._lock.release()

    def close(self, code: int = NORMAL, reason: str = "") -> None:
        """Start or answer the closing handshake; never raises or waits long."""
        if self._closing:
            return
        if not self._lock.acquire(timeout=1):
            # A send is stuck on that browser.
            self.abort()
            return
        try:
            if self._closing:
                return
            self._closing = True
            timeout = self._sock.gettimeout()
            self._sock.settimeout(2)
            payload = struct.pack("!H", code) + reason.encode("utf-8")[:120]
            try:
                self._sock.sendall(struct.pack("!BB", 0x80 | CLOSE, len(payload)) + payload)
            except (OSError, ValueError):
                self._aborted = True
            finally:
                try:
                    self._sock.settimeout(timeout)
                except OSError:
                    pass
        finally:
            self._lock.release()

    def abort(self) -> None:
        """Tear the connection down, waking up a blocked recv() or send()."""
        self._closing = True
        self._aborted = True
        try:
            # Not the TLS shutdown, another thread may be using that state.
            socket.socket.shutdown(self._sock, socket.SHUT_RDWR)
        except OSError:
            pass
