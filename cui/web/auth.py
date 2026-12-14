# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Web console logins with root's password, or a one-time one while root has none."""
import collections
import hmac
import ipaddress
import os
import secrets
import threading
import time
from typing import Optional

SHADOW = os.environ.get("CUI_WEB_SHADOW", "/etc/shadow")
# No 0/O and 1/I/L, they look alike.
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
OTP_LENGTH = 12
OTP_LIFETIME = 15 * 60

PASSWORD = "password"
OTP = "otp"


def root_hash(shadow: str = SHADOW) -> str:
    """The password field of root in the shadow file; '' if unknown."""
    try:
        with open(shadow, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                fields = line.rstrip("\n").split(":")
                if fields[0] == "root" and len(fields) > 1:
                    return fields[1]
    except OSError:
        pass
    return ""


def usable(field: str) -> bool:
    """True if field is a password one can log in with: not locked or disabled."""
    return bool(field) and not field.startswith(("!", "*"))


def mode(shadow: str = SHADOW) -> str:
    """PASSWORD once root has a usable password, else OTP."""
    return PASSWORD if usable(root_hash(shadow)) else OTP


_PAM_LOCK = threading.Lock()


def check_root_password(password: str, shadow: str = SHADOW) -> bool:
    """True if password is root's password, checked through PAM."""
    if not password or "\0" in password or len(password) > 512 \
            or not usable(root_hash(shadow)):
        return False
    from cui import util  # pylint: disable=import-outside-toplevel
    with _PAM_LOCK:
        return util.authenticate_user("root", password)


def new_otp() -> str:
    return "".join(secrets.choice(ALPHABET) for _index in range(OTP_LENGTH))


def show_otp(otp: str) -> str:
    """The way the console shows the password: XXXX-XXXX-XXXX."""
    return "-".join(otp[i:i + 4] for i in range(0, len(otp), 4))


def normalise_otp(text: str) -> str:
    return "".join(char for char in text.upper() if char.isalnum())


def same_otp(typed: str, otp: str) -> bool:
    if len(otp) != OTP_LENGTH or len(typed) > 64:
        return False
    return hmac.compare_digest(normalise_otp(typed).encode("utf-8"),
                               otp.encode("utf-8"))


def otp_info(path: str):
    """(one-time password, expiry time) from path; None if none still works."""
    try:
        with open(path, "r", encoding="ascii") as handle:
            otp, expires = handle.read().split()
        expires = float(expires)
    except (OSError, ValueError):
        return None
    if len(otp) != OTP_LENGTH or any(char not in ALPHABET for char in otp):
        return None
    # A clock set back must not stretch the lifetime.
    if not time.time() < expires <= time.time() + OTP_LIFETIME + 60:
        return None
    return otp, expires


def read_otp(path: str) -> str:
    """The one-time password in path, '' if there is none that works."""
    found = otp_info(path)
    return found[0] if found else ""


def write_otp(path: str, lifetime: int = OTP_LIFETIME) -> str:
    """Put a new one-time password into path and return it."""
    otp = new_otp()
    write_private(path, ("%s %d\n" % (otp, int(time.time()) + lifetime)).encode("ascii"))
    return otp


def remove_otp(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def write_private(path: str, data: bytes) -> None:
    """Replace path atomically with a file only root can read."""
    temporary = "%s.%d.tmp" % (path, os.getpid())
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
    os.replace(temporary, path)


def client_key(address: str, prefix: int = 56) -> str:
    """The key clients are counted by: IPv4 address or IPv6 network."""
    try:
        parsed = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return address
    if parsed.version == 6 and parsed.ipv4_mapped is not None:
        return str(parsed.ipv4_mapped)
    if parsed.version == 6:
        # One host may use any address of its /64; one customer often gets a /56.
        return str(ipaddress.ip_network("%s/%d" % (parsed, prefix), strict=False))
    return str(parsed)


class Limiter:
    """Counts failed logins per client."""

    def __init__(self, attempts: int = 5, window: float = 900):
        self._lock = threading.Lock()
        self._attempts = attempts
        self._window = window
        self._clients = {}  # type: dict

    def wait(self, address: str) -> Optional[int]:
        """Seconds the client has to wait before it may try again, or None."""
        with self._lock:
            return self._wait(client_key(address), time.monotonic())

    def _wait(self, key: str, now: float) -> Optional[int]:
        times = self._clients.get(key)
        if times is None:
            return None
        while times and now - times[0] >= self._window:
            times.popleft()
        if not times:
            del self._clients[key]
            return None
        if len(times) >= self._attempts:
            return int(self._window - (now - times[0])) + 1
        return None

    def attempt(self, address: str) -> Optional[int]:
        """Like wait(), but counts the attempt first, so parallel ones count too."""
        key = client_key(address)
        now = time.monotonic()
        with self._lock:
            wait = self._wait(key, now)
            if wait is None:
                self._record(key, now)
            return wait

    def failed(self, address: str) -> None:
        with self._lock:
            self._record(client_key(address), time.monotonic())

    def _record(self, key: str, now: float) -> None:
        if len(self._clients) > 10000:
            # Forget the oldest.
            for stale in list(self._clients)[:5000]:
                del self._clients[stale]
        self._clients.setdefault(key, collections.deque()).append(now)

    def succeeded(self, address: str) -> None:
        with self._lock:
            self._clients.pop(client_key(address), None)
