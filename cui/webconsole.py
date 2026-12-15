# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""State, service and firewall of the web console."""
import json
import os
import shutil
import socket
import subprocess
import time
from typing import List, Optional, Tuple

from cui import status
from cui.web import HOST_DIR, LOGIN_FILE, OTP_FILE, PORT, SERVER_FILE, SOCKET_UNIT, UNIT, auth

SHOW_SECONDS = 120


class State:
    """The web console as it runs now."""

    def __init__(self, data: dict):
        self.pid = int(data.get("pid") or 0)
        self.port = int(data.get("port") or PORT)
        self.certificate = str(data.get("certificate") or "")
        self.fingerprint = str(data.get("fingerprint") or "")
        self.mode = auth.mode()
        found = auth.otp_info(OTP_FILE) if self.mode == auth.OTP else None
        self.otp, self.otp_expires = found if found else ("", 0.0)
        self.login = _login()
        self.busy = session_busy()

    def key(self) -> tuple:
        """What a page has to show anew when it changes."""
        return (self.port, self.mode, self.otp, self.certificate,
                self.fingerprint, self.login, self.busy)


def _login() -> Optional[Tuple[str, float]]:
    """(address, since when) of the current web login, if there is one."""
    try:
        with open(LOGIN_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return str(data["address"]), float(data["created"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def in_web_session() -> bool:
    """True if this CUI runs in a browser rather than on the console."""
    return os.environ.get("CUI_WEB") == "1"


def state(path: str = SERVER_FILE) -> Optional[State]:
    """The running web console; None if it does not run."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        found = State(data)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if found.pid <= 0:
        return None
    try:
        os.kill(found.pid, 0)
    except ProcessLookupError:
        return None
    except OSError:
        pass
    return found


def show_otp(otp: str) -> str:
    return auth.show_otp(otp)


def make_otp() -> str:
    """Replace the one-time password; '' if root has a password or on error."""
    if auth.mode() != auth.OTP:
        return ""
    try:
        return auth.write_otp(OTP_FILE)
    except OSError:
        return ""


class Shown:
    """The one-time password this console has made and shows for a while."""

    def __init__(self):
        self.otp = ""
        self.until = 0.0

    def make(self) -> bool:
        self.otp = make_otp()
        self.until = time.monotonic() + SHOW_SECONDS
        return bool(self.otp)

    def visible(self, running: Optional[State]) -> str:
        """The password while it is current and younger than SHOW_SECONDS; else ''."""
        if not self.otp or running is None or running.otp != self.otp \
                or time.monotonic() >= self.until:
            return ""
        return self.otp


def end_login() -> bool:
    """Log out whoever is logged in to the web console."""
    try:
        os.unlink(LOGIN_FILE)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def session_busy() -> bool:
    """True while a command started from the web console runs or waits for Enter."""
    from cui.web import host  # pylint: disable=import-outside-toplevel
    try:
        with open(os.path.join(HOST_DIR, "host.json"), "r", encoding="utf-8") as handle:
            cui = int(json.load(handle).get("cui", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    return host.is_busy(os.path.join(HOST_DIR, host.BUSY_NAME), cui)


def end_session(force: bool = False) -> None:
    """Close the CUI of the web console; unless force, not while a command runs."""
    from cui.web import host  # pylint: disable=import-outside-toplevel
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(5)
        sock.connect(os.path.join(HOST_DIR, host.SOCKET_NAME))
        host.send_frame(sock, host.TERMINATE, b"force" if force else b"")
        if force:
            # The host ends the CUI and then closes the connection.
            sock.settimeout(10)
            while sock.recv(4096):
                pass
    except OSError:
        pass
    finally:
        sock.close()


def urls(port: int) -> List[str]:
    """Where browsers reach the web console."""
    found = ["https://%s:%d/" % (status.hostname(), port)]
    for address, _name in status.addresses():
        host = "[%s]" % address if ":" in address else address
        found.append("https://%s:%d/" % (host, port))
    return found


def _c_locale() -> dict:
    env = dict(os.environ, LC_ALL="C", LANG="C")
    env.pop("LANGUAGE", None)
    return env


def _systemctl(*args) -> Tuple[int, str]:
    try:
        done = subprocess.run(["systemctl"] + list(args), stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, check=False, timeout=30,
                              env=_c_locale())
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return done.returncode, done.stdout.decode(errors="replace").strip()


def installed() -> bool:
    """True if the service exists on this system."""
    code, out = _systemctl("show", "-p", "LoadState", "--value", UNIT)
    return code == 0 and out not in ("", "not-found")


def enabled() -> bool:
    return _systemctl("is-enabled", UNIT)[1] in ("enabled", "enabled-runtime")


def switch(on: bool, force: bool = False) -> bool:
    """Enable and start the service and its socket, or disable and stop them."""
    if on:
        return _systemctl("enable", "--now", SOCKET_UNIT, UNIT)[0] == 0
    # The server first, else a browser could reconnect and start a new session.
    ok = _systemctl("disable", "--now", SOCKET_UNIT, UNIT)[0] == 0
    end_session(force)
    end_login()
    auth.remove_otp(OTP_FILE)
    return ok


# --- firewall ----------------------------------------------------------------

def _run(command: List[str]) -> Tuple[int, str]:
    if not shutil.which(command[0]):
        return 127, ""
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, check=False, timeout=60,
                              env=_c_locale())
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return done.returncode, done.stdout.decode(errors="replace").strip()


def _zones() -> List[str]:
    """The active zones of firewalld that have interfaces or sources."""
    code, out = _run(["firewall-cmd", "--get-active-zones"])
    if code != 0:
        return []
    # The details of a zone are indented.
    return [line.split()[0] for line in out.splitlines()
            if line and not line[0].isspace() and line.split()]


def firewall(port: int) -> Tuple[str, Optional[bool]]:
    """(active firewall or "", whether port is open or None if unknown). Slow."""
    code, out = _run(["firewall-cmd", "--state"])
    if code == 0 and out == "running":
        zones = _zones() or [_run(["firewall-cmd", "--get-default-zone"])[1]]
        for zone in zones:
            code, out = _run(["firewall-cmd", "--zone=" + zone,
                              "--query-port=%d/tcp" % port])
            if out not in ("yes", "no"):
                return "firewalld", None
            if out == "no":
                return "firewalld", False
        return "firewalld", True
    code, out = _run(["ufw", "status"])
    if code == 0 and out.lower().startswith("status: active"):
        allowed = any(line.split()[:1] in (["%d" % port], ["%d/tcp" % port])
                      and "ALLOW" in line for line in out.splitlines())
        return "ufw", allowed
    return "", None


def open_port(port: int) -> bool:
    """Open the port in the active firewall, now and after a reboot."""
    name, _open = firewall(port)
    if name == "firewalld":
        rule = "--add-port=%d/tcp" % port
        ok = True
        for zone in _zones() or [_run(["firewall-cmd", "--get-default-zone"])[1]]:
            for permanent in (["--permanent"], []):
                ok = _run(["firewall-cmd"] + permanent + ["--zone=" + zone, rule])[0] == 0 \
                    and ok
        return ok
    if name == "ufw":
        return _run(["ufw", "allow", "%d/tcp" % port])[0] == 0
    return True
