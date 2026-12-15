# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""HTTPS server of the web console."""
import gettext
import gzip
import hashlib
import hmac
import collections
import http.server
import io
import json
import os
import re
import secrets
import shutil
import signal
import socket
import socketserver
import ssl
import subprocess
import sys
import syslog
import threading
import time
from typing import Callable, Optional, Tuple
from urllib.parse import urlsplit

from cui import util, web
from cui.web import auth, host, tls, ws

SHADOW = auth.SHADOW
MAX_CONNECTIONS = 32
MAX_PER_CLIENT = 8
MAX_BODY = 4096
IDLE_DETACHED = 30 * 60
IDLE_INPUT = 30 * 60
MAX_LOGIN = 12 * 3600
# Seconds a failed attempt holds up all others.
FAILURE_PAUSE = 1.5
# For a whole request head, and for idle connections.
HEAD_SECONDS = 10
AUTH_SECONDS = 5
# Unconfirmed output: above HIGH_WATER it is dropped, below LOW_WATER the CUI redraws.
HIGH_WATER = 2 << 20
LOW_WATER = 256 << 10
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
          ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
_HOST = re.compile(r"^[A-Za-z0-9.\-]+(:[0-9]{1,5})?$|^\[[0-9A-Fa-f:.]+\](:[0-9]{1,5})?$")
_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; img-src 'self' data:; font-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def log(message: str, priority: int = syslog.LOG_INFO) -> None:
    syslog.syslog(priority, message)
    if os.environ.get("CUI_WEB_DEBUG"):
        print(message, file=sys.stderr, flush=True)


def log_auth(message: str) -> None:
    syslog.syslog(syslog.LOG_AUTHPRIV | syslog.LOG_NOTICE, message)
    if os.environ.get("CUI_WEB_DEBUG"):
        print(message, file=sys.stderr, flush=True)


def plain_address(address: str) -> str:
    """The client address, IPv4-mapped ones as IPv4."""
    return address[7:] if address.startswith("::ffff:") and "." in address else address


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _size(cols: int, rows: int) -> bytes:
    return host.pack_size(*host.clamp_size(cols, rows))


def _notify(state: str) -> None:
    """Tell systemd (Type=notify) how the service is doing."""
    address = os.environ.get("NOTIFY_SOCKET", "")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        sock.sendto(state.encode("ascii"), address)
    except OSError:
        pass
    finally:
        sock.close()


def texts(lang: str) -> dict:
    """The texts of the web page in lang."""
    _ = gettext.translation("cui", util.local_locale_dir(), languages=[lang],
                            fallback=True).gettext
    return {
        "title": _("grommunio console"),
        "login_title": _("Log in"),
        "login": _("Log in"),
        "password_intro": _("Log in with the password of the system user root."),
        "password_label": _("Password of root"),
        "otp_intro": _(
            "The system user root has no password yet, so the web console asks for "
            "a one-time password. On the console of this server, choose \"Show "
            "one-time password\" on the start page or under Tools, Web console; "
            "or run \"grommunio-cui --web-otp\" as root."),
        "otp_label": _("One-time password"),
        "certificate_note": _(
            "If your browser warned about the certificate: the console of this "
            "server shows its fingerprint under Tools, Web console. Compare it with "
            "the one your browser shows before you log in."),
        "logout": _("Log out"),
        "reconnecting": _("The connection was lost. Connecting again ..."),
        "reload_hint": _("If this persists, load the page again."),
        "reload": _("Load again"),
        "ended": _("The console has been closed."),
        "start_again": _("Start again"),
        "taken": _("The console has been opened in another window."),
        "take_back": _("Use it here"),
        "old": _("A console started by an earlier version is still running a "
                 "command. Finish it on the console of the server, or wait until "
                 "it is done, then try again."),
        "unreachable": _("The server cannot be reached."),
        "retry": _("Try again"),
        "wrong_password": _("The password is not correct."),
        "wrong_otp": _("The one-time password is not correct, has been used, or "
                       "is older than 15 minutes."),
        "too_many": _("Too many failed attempts. Try again in %d seconds."),
        "no_pam": _("Logging in is not possible: python3-pamela is not installed "
                    "on this server."),
    }


class Login:
    """The one login, kept in a file for a restarted server and for the console."""

    def __init__(self, token_hash: str, address: str, created: float):
        self.token_hash = token_hash
        self.address = address
        self.created = created
        # When a browser was last attached.
        self.seen = time.time()

    def save(self) -> None:
        auth.write_private(web.LOGIN_FILE, json.dumps({
            "token": self.token_hash, "address": self.address,
            "created": self.created}).encode("utf-8"))

    @classmethod
    def load(cls) -> Optional["Login"]:
        try:
            with open(web.LOGIN_FILE, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return cls(str(data["token"]), str(data["address"]), float(data["created"]))
        except (OSError, ValueError, KeyError, TypeError):
            return None


# --- the session host ------------------------------------------------------------

def _host_info() -> Tuple[int, int, int]:
    """(pid, version, pid of the CUI) of the running session host, or zeros."""
    try:
        with open(os.path.join(web.HOST_DIR, "host.json"), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        pid = int(data["pid"])
        version = int(data.get("version", 0))
        cui = int(data.get("cui", 0))
    except (OSError, ValueError, KeyError, TypeError):
        return 0, 0, 0
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return 0, 0, 0
    except OSError:
        pass
    return pid, version, cui


def _connect_host() -> Optional[socket.socket]:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(os.path.join(web.HOST_DIR, host.SOCKET_NAME))
    except OSError:
        sock.close()
        return None
    return sock


def _end_host() -> None:
    """Close the CUI, unless a command such as an update still runs in it."""
    if not _host_info()[0]:
        return
    link = _connect_host()
    if link is None:
        return
    try:
        host.send_frame(link, host.TERMINATE)
    except OSError:
        pass
    finally:
        link.close()


def _start_host(cols: int, rows: int) -> Optional[socket.socket]:
    """Start the session host and connect to it."""
    if os.path.isdir(web.HOST_DIR) and not _host_info()[0]:
        # Left over by a crashed host.
        shutil.rmtree(web.HOST_DIR, ignore_errors=True)
    os.makedirs(web.HOST_DIR, mode=0o700, exist_ok=True)
    command = [sys.executable, "-s", "-m", "cui.web.host", "--dir", web.HOST_DIR,
               "--cols", str(cols), "--rows", str(rows)]
    if "INVOCATION_ID" in os.environ:
        # A scope of its own, else stopping the service would end the CUI too.
        runner = shutil.which("systemd-run", path=_PATH)
        if runner is None:
            log("systemd-run is missing; the web console cannot start", syslog.LOG_ERR)
            return None
        command = [runner, "--scope", "--quiet", "--collect",
                   "--unit=grommunio-cui-web-session-%s" % secrets.token_hex(4),
                   "--description=grommunio-cui web console session", "--"] + command
    environment = {"PATH": _PATH, "PYTHONPATH": ROOT,
                   "LANG": os.environ.get("LANG", "C.UTF-8")}
    environment.update(host.overrides())
    process = subprocess.Popen(
        command, cwd=ROOT, env=environment, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    # Reap it when it ends.
    threading.Thread(target=process.wait, daemon=True).start()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if _host_info()[0]:
            sock = _connect_host()
            if sock is not None:
                return sock
        if process.poll() is not None:
            break
        time.sleep(0.05)
    log("Could not start the console (%s)" % os.path.basename(command[0]), syslog.LOG_ERR)
    return None


# --- the web console ---------------------------------------------------------

class Console:
    """State shared by all connections."""

    def __init__(self, port: int):
        self.port = port
        self.lock = threading.Lock()
        self.check_lock = threading.Lock()
        self.limiter = auth.Limiter()
        self.certificates = tls.Certificates(log)
        self.login = Login.load()
        self.connection = None  # type: Optional[ws.Connection]
        # ID of the attached browser window.
        self.window = None  # type: Optional[str]
        # Held while the host is looked up or started.
        self.host_lock = threading.Lock()
        self.last_input = time.monotonic()
        # When a command run from the CUI last wrote something.
        self.last_output = 0.0
        self.wakeup = threading.Event()
        self._connections = set()  # type: set
        self._texts = {}  # type: dict
        self._info = {}  # type: dict
        self._lang = ("", 0.0)

    def texts(self) -> tuple:
        """(language, texts) of the system."""
        # localectl is slow, so ask once a minute.
        lang, when = self._lang
        if not lang or time.monotonic() - when > 60:
            lang = host.system_locale().split(".")[0].split("@")[0] or "C"
            self._lang = (lang, time.monotonic())
        if lang not in self._texts:
            self._texts[lang] = texts(lang)
        return lang, self._texts[lang]

    # --- logging in ------------------------------------------------------------

    def logged_in(self, token: str) -> bool:
        with self.lock:
            login = self.login
        # The console ends a login by removing the file.
        return bool(token) and login is not None \
            and hmac.compare_digest(login.token_hash, _hash(token)) \
            and os.path.exists(web.LOGIN_FILE)

    def check_secret(self, secret: str) -> tuple:
        """(success, mode). A one-time password works once."""
        with self.check_lock:
            mode = auth.mode(SHADOW)
            try:
                if mode == auth.PASSWORD:
                    ok = auth.check_root_password(secret, SHADOW)
                else:
                    ok = auth.same_otp(secret, auth.read_otp(web.OTP_FILE))
                    if ok:
                        auth.remove_otp(web.OTP_FILE)
            except Exception as exc:  # pylint: disable=broad-except
                log("Checking a login failed: %r" % exc, syslog.LOG_ERR)
                ok = False
            if not ok:
                time.sleep(FAILURE_PAUSE)
            return ok, mode

    def start_login(self, address: str) -> str:
        """Make a new login the current one; returns its token."""
        token = secrets.token_urlsafe(32)
        login = Login(_hash(token), address, time.time())
        login.save()
        with self.lock:
            self.login = login
            previous = self.connection
        if previous is not None:
            previous.close(4401, "replaced")
            previous.abort()
        self.last_input = time.monotonic()
        return token

    def end_login(self, why: str) -> None:
        with self.lock:
            login, self.login = self.login, None
            connection = self.connection
        try:
            os.unlink(web.LOGIN_FILE)
        except OSError:
            pass
        if connection is not None:
            connection.close(4401, why)
            connection.abort()
        _end_host()
        if login is not None:
            log_auth("Web console login of root from %s ended: %s"
                     % (plain_address(login.address), why))

    # --- background ------------------------------------------------------------

    def housekeeping(self) -> None:
        while True:
            self.wakeup.wait(5)
            self.wakeup.clear()
            try:
                self.certificates.context()
                self._otp()
                self._expire()
                self.write_info()
            except Exception as exc:  # pylint: disable=broad-except
                log("Housekeeping failed: %s" % exc, syslog.LOG_ERR)

    @staticmethod
    def _otp() -> None:
        """Remove the one-time password once it has run out or root has a password."""
        if os.path.exists(web.OTP_FILE) and (
                auth.mode(SHADOW) != auth.OTP or not auth.read_otp(web.OTP_FILE)):
            auth.remove_otp(web.OTP_FILE)

    def write_info(self) -> None:
        """Tell the console what it shows of the web console."""
        info = {"pid": os.getpid(), "port": self.port,
                "certificate": self.certificates.kind,
                "fingerprint": self.certificates.fingerprint}
        if info != self._info:
            auth.write_private(web.SERVER_FILE, json.dumps(info).encode("utf-8"))
            self._info = info

    def _expire(self) -> None:
        with self.lock:
            login = self.login
            attached = self.connection is not None
        if login is None:
            return
        if not os.path.exists(web.LOGIN_FILE):
            self.end_login("ended at the console")
            return
        now = time.time()
        if attached:
            login.seen = now
        # Nobody types while watching an update, so output counts as well.
        active = max(self.last_input, self.last_output)
        if now - login.created > MAX_LOGIN:
            self.end_login("expired")
        elif not attached and now - login.seen > IDLE_DETACHED:
            self.end_login("expired")
        elif attached and time.monotonic() - active > IDLE_INPUT:
            self.end_login("idle")

    def watchdog(self) -> None:
        """Ping the browsers; drop those that stopped answering or taking data."""
        while True:
            time.sleep(10)
            now = time.monotonic()
            with self.lock:
                connections = list(self._connections)
            for connection in connections:
                sending = connection.sending_since
                if (sending is not None and now - sending > 30) \
                        or now - connection.last_seen > 75:
                    connection.abort()
                else:
                    connection.try_ping()

    # --- a browser at work -------------------------------------------------------

    def serve(self, connection: ws.Connection,
              on_login: Callable[[], None] = lambda: None) -> None:
        """Let a new WebSocket prove a login, then connect it with the CUI."""
        with self.lock:
            self._connections.add(connection)
        timer = threading.Timer(AUTH_SECONDS, connection.abort)
        timer.daemon = True
        timer.start()
        try:
            kind, data = connection.recv()
            timer.cancel()
            message = json.loads(data.decode("utf-8")) if kind == ws.TEXT else None
            if not isinstance(message, dict) or message.get("t") != "auth" \
                    or not isinstance(message.get("token"), str) \
                    or not self.logged_in(message["token"]):
                connection.close(4401, "not logged in")
                return
            on_login()
            cols, rows = message.get("c"), message.get("r")
            if not isinstance(cols, int) or not isinstance(rows, int):
                cols, rows = 120, 40
            window = message.get("w")
            if not isinstance(window, str) or len(window) > 64:
                window = None
            self._bridge(connection, cols, rows, message.get("ack") is True,
                         window, message.get("again") is True)
        except ws.ProtocolError as exc:
            connection.close(exc.code)
        except (ws.Closed, EOFError, OSError, ValueError):
            pass
        finally:
            timer.cancel()
            with self.lock:
                self._connections.discard(connection)
            connection.abort()

    def _bridge(self, connection: ws.Connection, cols: int, rows: int,
                flow: bool, window: Optional[str] = None, again: bool = False) -> None:
        """Relay between the browser and the session host until either goes."""
        with self.lock:
            previous = self.connection
            # A window reconnecting on its own does not take the console from another.
            if again and previous is not None and window is not None \
                    and self.window is not None and window != self.window:
                taken = True
            else:
                taken = False
                self.connection = connection
                self.window = window
        if taken:
            connection.close(4409, "taken")
            return
        if previous is not None:
            # 4409 keeps the other window from reconnecting.
            previous.close(4409, "taken")
            previous.abort()
        link = None
        try:
            with self.host_lock:
                with self.lock:
                    if self.connection is not connection:
                        # Another window came meanwhile.
                        return
                pid, version, _cui = _host_info()
                if pid and version != host.VERSION:
                    # Not ended, it may be running an update.
                    connection.send_text('{"t":"old"}')
                    connection.close(4000, "old console")
                    return
                link = _connect_host() if pid else None
                if link is None:
                    link = _start_host(cols, rows)
                if link is None:
                    connection.send_text('{"t":"exit"}')
                    connection.close(4000, "no console")
                    return
                self.last_input = time.monotonic()
                host.send_frame(link, host.ATTACH, _size(cols, rows))
            relay = _Relay(link, connection, cols, rows, flow, self)
            pump = threading.Thread(target=relay.pump, daemon=True)
            pump.start()
            relay.from_browser(self)
        finally:
            with self.lock:
                if self.connection is connection:
                    self.connection = None
                    self.window = None
                login = self.login
            if login is not None:
                login.seen = time.time()
            if link is not None:
                try:
                    link.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                link.close()


class _Relay:
    """The traffic of one browser: input, output, and confirmations of what it drew."""

    def __init__(self, link: socket.socket, connection: ws.Connection,
                 cols: int, rows: int, flow: bool, console: "Console"):
        self.link = link
        self.connection = connection
        self.console = console
        self.size = (cols, rows)
        # Older pages do not confirm output.
        self.flow = flow
        self.lock = threading.Lock()
        self.unconfirmed = 0
        self.dropped = False
        self.busy_file = os.path.join(web.HOST_DIR, host.BUSY_NAME)

    def from_browser(self, console: Console) -> None:
        while True:
            kind, data = self.connection.recv()
            if kind != ws.TEXT:
                continue
            message = json.loads(data.decode("utf-8"))
            if not isinstance(message, dict):
                continue
            what = message.get("t")
            if what in ("in", "bin"):
                text = message.get("d")
                if not isinstance(text, str):
                    continue
                # Mouse reports of the old X10 encoding come as bytes.
                payload = text.encode("latin-1" if what == "bin" else "utf-8",
                                      errors="replace")
                console.last_input = time.monotonic()
                host.send_frame(self.link, host.INPUT, payload)
            elif what == "rs":
                cols, rows = message.get("c"), message.get("r")
                if isinstance(cols, int) and isinstance(rows, int):
                    self.size = (cols, rows)
                    host.send_frame(self.link, host.RESIZE, _size(cols, rows))
            elif what == "ack":
                count = message.get("n")
                if isinstance(count, int) and count > 0:
                    self._confirmed(count)

    def _confirmed(self, count: int) -> None:
        with self.lock:
            self.unconfirmed = max(0, self.unconfirmed - count)
            redraw = self.dropped and self.unconfirmed < LOW_WATER
            if redraw:
                self.dropped = False
        if redraw:
            # ATTACH redraws, or replays the output of a command.
            host.send_frame(self.link, host.ATTACH, _size(*self.size))

    def pump(self) -> None:
        reader = host.FrameReader(self.link)
        try:
            while True:
                kind, payload = reader.read_frame()
                if kind == host.OUTPUT:
                    if os.path.exists(self.busy_file):
                        self.console.last_output = time.monotonic()
                    if self.flow:
                        with self.lock:
                            if self.dropped or self.unconfirmed > HIGH_WATER:
                                self.dropped = True
                                continue
                            self.unconfirmed += len(payload)
                    self.connection.send_binary(payload)
                elif kind == host.EXITED:
                    # The CUI has ended (F10, Exit); the login stays.
                    self.connection.send_text('{"t":"exit"}')
                    self.connection.close(4000, "closed")
                    break
        except (EOFError, OSError, ws.Closed):
            pass
        finally:
            self.connection.abort()


# --- HTTP --------------------------------------------------------------------

class _HeadReader(io.RawIOBase):
    """Unbuffered reader with one deadline for a whole request head."""

    def __init__(self, sock: socket.socket, idle: float):
        super().__init__()
        self._sock = sock
        self._idle = idle
        self.deadline = None  # type: Optional[float]

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        if self.deadline is None:
            return self._sock.recv_into(buffer)
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise socket.timeout("request too slow")
        self._sock.settimeout(left)
        try:
            return self._sock.recv_into(buffer)
        finally:
            # Writing the answer has its own timeout.
            self._sock.settimeout(self._idle)


class _DeadlineWriter(io.BufferedIOBase):
    """Writer with one deadline for a whole answer."""

    def __init__(self, sock: socket.socket, seconds: float):
        super().__init__()
        self._sock = sock
        self._seconds = seconds

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        view = memoryview(data)
        length = len(view)
        deadline = time.monotonic() + self._seconds
        try:
            while view:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise socket.timeout("answer not taken in time")
                self._sock.settimeout(left)
                sent = self._sock.send(view[:262144])
                view = view[sent:]
        finally:
            self._sock.settimeout(self._seconds)
        return length


class Handler(http.server.BaseHTTPRequestHandler):
    """Requests of one connection."""

    protocol_version = "HTTP/1.1"
    server_version = "grommunio-cui"
    sys_version = ""
    timeout = 30
    # No read-ahead: after a WebSocket upgrade the socket belongs to ws.Connection.
    rbufsize = 0
    server = None  # type: Server

    def version_string(self) -> str:
        return self.server_version

    def log_message(self, format, *args):  # pylint: disable=redefined-builtin
        pass  # No access log.

    @property
    def console(self) -> Console:
        return self.server.console

    def setup(self):
        super().setup()
        self.rfile = _HeadReader(self.connection, self.timeout)
        self.wfile = _DeadlineWriter(self.connection, self.timeout)

    def handle_one_request(self):
        # Closes idle connections, too.
        self.rfile.deadline = time.monotonic() + HEAD_SECONDS
        super().handle_one_request()

    def parse_request(self):
        ok = super().parse_request()
        # Once more for the body.
        self.rfile.deadline = time.monotonic() + HEAD_SECONDS
        return ok

    def address(self) -> str:
        return plain_address(self.client_address[0])

    # --- answers ---------------------------------------------------------------

    def _common_headers(self) -> None:
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")

    def send_json(self, status: int, data: dict) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self._common_headers()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_plain(self, status: int) -> None:
        body = self.responses.get(status, ("",))[0].encode("utf-8")
        self.send_response(status)
        self._common_headers()
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_static(self, name: str) -> None:
        found = self.server.static(name)
        if found is None:
            self.send_plain(404)
            return
        body, packed, kind, tag = found
        if self.headers.get("If-None-Match") == tag:
            self.send_response(304)
            self._common_headers()
            self.send_header("ETag", tag)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if packed is not None and "gzip" in self.headers.get("Accept-Encoding", ""):
            body, encoding = packed, "gzip"
        else:
            encoding = None
        self.send_response(200)
        self._common_headers()
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        if encoding:
            self.send_header("Content-Encoding", encoding)
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("ETag", tag)
        # Revalidate: after an update the page needs the matching scripts.
        self.send_header("Cache-Control", "no-store" if name == "index.html" else "no-cache")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    # --- requests --------------------------------------------------------------

    def do_GET(self):  # pylint: disable=invalid-name
        path = urlsplit(self.path).path
        if path == "/":
            self.send_static("index.html")
        elif path.startswith("/static/"):
            self.send_static(path[len("/static/"):])
        elif path == "/api/state":
            self.api_state()
        elif path == "/ws":
            self.websocket()
        else:
            self.send_plain(404)

    def do_HEAD(self):  # pylint: disable=invalid-name
        path = urlsplit(self.path).path
        if path == "/" or path.startswith("/static/"):
            self.do_GET()
        else:
            self.send_plain(405)

    def do_POST(self):  # pylint: disable=invalid-name
        path = urlsplit(self.path).path
        if path == "/api/login":
            self.api_login()
        elif path == "/api/logout":
            self.api_logout()
        else:
            self.send_plain(404)

    def same_origin(self) -> bool:
        """False for requests from other sites; browsers send Origin with every POST."""
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        return origin.lower() == "https://" + self.headers.get("Host", "").lower()

    def read_json(self) -> Optional[dict]:
        """The JSON object in the body, or None after answering an error."""
        if not self.same_origin():
            self.send_plain(403)
            return None
        kind = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            length = -1
        if kind != "application/json" or not 0 <= length <= MAX_BODY:
            self.send_plain(400)
            return None
        body = b""
        while len(body) < length:
            chunk = self.rfile.read(length - len(body))
            if not chunk:
                break
            body += chunk
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            data = None
        if not isinstance(data, dict):
            self.send_plain(400)
            return None
        return data

    def token(self) -> str:
        scheme, _sep, value = self.headers.get("Authorization", "").partition(" ")
        return value.strip() if scheme.lower() == "bearer" else ""

    def api_state(self) -> None:
        lang, words = self.console.texts()
        self.send_json(200, {
            "authenticated": self.console.logged_in(self.token()),
            "mode": auth.mode(SHADOW),
            "host": socket.gethostname(),
            "lang": lang.split("_")[0] if lang not in ("C", "POSIX") else "en",
            "certificate": self.console.certificates.kind,
            "text": words,
        })

    def api_login(self) -> None:
        data = self.read_json()
        if data is None:
            return
        _lang, words = self.console.texts()
        address = self.address()
        if auth.mode(SHADOW) == auth.PASSWORD and not util.pam_available():
            self.send_json(503, {"error": words["no_pam"], "mode": auth.PASSWORD})
            return
        # Counted first, a success clears it.
        wait = self.console.limiter.attempt(address)
        if wait is not None:
            self.send_json(429, {"error": words["too_many"] % wait, "retry": wait})
            return
        secret = data.get("secret")
        ok, mode = self.console.check_secret(secret if isinstance(secret, str) else "")
        method = "one-time password" if mode == auth.OTP else "password"
        if not ok:
            log_auth("Failed web console login of root from %s (%s)" % (address, method))
            self.send_json(401, {
                "error": words["wrong_otp" if mode == auth.OTP else "wrong_password"],
                "mode": mode})
            return
        self.console.limiter.succeeded(address)
        token = self.console.start_login(address)
        log_auth("Web console login of root from %s (%s)" % (address, method))
        self.console.wakeup.set()
        self.send_json(200, {"ok": True, "token": token})

    def api_logout(self) -> None:
        if self.read_json() is None:
            return
        if self.console.logged_in(self.token()):
            self.console.end_login("logged out")
        self.send_json(200, {"ok": True})

    def websocket(self) -> None:
        headers = self.headers
        key = headers.get("Sec-WebSocket-Key", "")
        if headers.get("Upgrade", "").lower() != "websocket" \
                or "upgrade" not in headers.get("Connection", "").lower() \
                or headers.get("Sec-WebSocket-Version") != "13" or not ws.valid_key(key):
            self.send_plain(400)
            return
        # Only the page itself may open the console.
        if headers.get("Origin", "").lower() != "https://" + headers.get("Host", "").lower():
            self.send_plain(403)
            return
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", ws.accept_key(key))
        self.end_headers()
        self.close_connection = True
        # For writes; the watchdog finds dead browsers.
        self.connection.settimeout(30)
        self.console.serve(ws.Connection(self.connection), self.server.protect)


class _Slot:
    """One connection, for the limits. A protected one is never dropped."""

    __slots__ = ("client", "sock", "since", "protected", "dropped")

    def __init__(self, client: str, sock: socket.socket):
        self.client = client
        self.sock = sock
        self.since = time.monotonic()
        self.protected = False
        self.dropped = False


def _shutdown(sock: socket.socket) -> None:
    """Wake up whoever uses sock, without touching its TLS state."""
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except (OSError, ValueError):
        pass


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """HTTPS server; each thread does the handshake of its connection."""

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, console: Console, address: tuple, family: int,
                 inherited: Optional[socket.socket] = None):
        self.address_family = family
        self.console = console
        self._active = set()  # type: set
        self._clients = {}  # type: dict
        self._clients_lock = threading.Lock()
        self._local = threading.local()
        self._files = {}  # type: dict
        self._files_lock = threading.Lock()
        super().__init__(address, Handler, bind_and_activate=False)
        if inherited is not None:
            self.socket.close()
            self.socket = inherited
            self.server_address = inherited.getsockname()
            self.server_name = "localhost"
            self.server_port = self.server_address[1]
            return
        try:
            if family == socket.AF_INET6:
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            self.server_bind()
            self.server_activate()
        except OSError:
            self.server_close()
            raise

    def server_bind(self):
        # HTTPServer would look the address up in DNS.
        socketserver.TCPServer.server_bind(self)
        self.server_name = "localhost"
        self.server_port = self.server_address[1]

    def _admit(self, client: str, request: socket.socket) -> Optional[_Slot]:
        """A slot for a connection from client, or None if there is no room."""
        with self._clients_lock:
            if self._clients.get(client, 0) >= MAX_PER_CLIENT:
                return None
            live = [slot for slot in self._active if not slot.dropped]
            if len(live) >= MAX_CONNECTIONS:
                # Drop the oldest connection of the client holding the most.
                candidates = [slot for slot in live if not slot.protected]
                if not candidates or len(self._active) >= MAX_CONNECTIONS + MAX_PER_CLIENT:
                    return None
                held = collections.Counter(slot.client for slot in live)
                victim = min(candidates,
                             key=lambda slot: (-held[slot.client], slot.since))
                victim.dropped = True
                _shutdown(victim.sock)
            slot = _Slot(client, request)
            self._active.add(slot)
            self._clients[client] = self._clients.get(client, 0) + 1
        return slot

    def _release(self, slot: _Slot) -> None:
        with self._clients_lock:
            self._active.discard(slot)
            count = self._clients.get(slot.client, 0) - 1
            if count > 0:
                self._clients[slot.client] = count
            else:
                self._clients.pop(slot.client, None)

    def protect(self) -> None:
        """The connection of this thread is the console of a proven login."""
        slot = getattr(self._local, "slot", None)
        if slot is not None:
            slot.protected = True

    def process_request(self, request, client_address):
        # A single site may have a whole IPv6 /48.
        slot = self._admit(auth.client_key(plain_address(client_address[0]), 48), request)
        if slot is None:
            self.shutdown_request(request)
            return
        thread = threading.Thread(target=self._serve, args=(request, client_address, slot),
                                  daemon=True)
        try:
            thread.start()
        except Exception:
            self._release(slot)
            self.shutdown_request(request)
            raise

    def _serve(self, request, client_address, slot: _Slot) -> None:
        self._local.slot = slot
        try:
            self.finish_request(request, client_address)
        except Exception:  # pylint: disable=broad-except
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)
            self._release(slot)

    def finish_request(self, request, client_address):
        request.settimeout(10)
        try:
            first = request.recv(1, socket.MSG_PEEK)
        except OSError:
            return
        if not first:
            return
        if first != b"\x16":
            _redirect_plain(request)
            return
        try:
            secure = self.console.certificates.context().wrap_socket(
                request, server_side=True, do_handshake_on_connect=False)
        except (OSError, ssl.SSLError, ValueError) as exc:
            log("TLS is not available: %s" % exc, syslog.LOG_ERR)
            return
        slot = getattr(self._local, "slot", None)
        if slot is not None:
            # wrap_socket() has taken over the file descriptor.
            slot.sock = secure
            if slot.dropped:
                secure.close()
                return
        try:
            secure.do_handshake()
            self.RequestHandlerClass(secure, client_address, self)
        except (OSError, ssl.SSLError, ValueError):
            pass
        finally:
            secure.close()

    def handle_error(self, request, client_address):
        log("Error in a request from %s: %r" % (plain_address(client_address[0]),
                                                sys.exc_info()[1]), syslog.LOG_ERR)

    def static(self, name: str):
        """(body, gzipped body or None, content type, ETag) of a page file, or None."""
        with self._files_lock:
            if name in self._files:
                return self._files[name]
        if not re.match(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*(/[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*)*$",
                        name):
            return None
        path = os.path.join(STATIC, name)
        kind = _TYPES.get(os.path.splitext(name)[1])
        if kind is None or not os.path.isfile(path) or os.path.islink(path):
            return None
        with open(path, "rb") as handle:
            body = handle.read()
        packed = gzip.compress(body, 6) if len(body) > 1024 else None
        found = (body, packed, kind, '"%s"' % hashlib.sha256(body).hexdigest()[:32])
        with self._files_lock:
            self._files[name] = found
        return found


def _redirect_plain(sock: socket.socket) -> None:
    """Redirect http:// to https://."""
    data = b""
    try:
        while b"\r\n\r\n" not in data and len(data) < 8192:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        hostname = ""
        for line in data.split(b"\r\n")[1:]:
            name, _sep, value = line.partition(b":")
            if name.strip().lower() == b"host":
                hostname = value.strip().decode("ascii", "replace")
        if _HOST.match(hostname):
            sock.sendall(("HTTP/1.1 301 Moved Permanently\r\nLocation: https://%s/\r\n"
                          "Content-Length: 0\r\nConnection: close\r\n\r\n"
                          % hostname).encode("ascii"))
        else:
            sock.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n"
                         b"Connection: close\r\n\r\n")
    except OSError:
        pass


def _inherited() -> Optional[socket.socket]:
    """The listening socket passed by systemd (grommunio-cui-web.socket), or None."""
    if os.environ.get("LISTEN_PID") != str(os.getpid()):
        return None
    count = os.environ.get("LISTEN_FDS", "0")
    for name in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"):
        os.environ.pop(name, None)
    if not count.isdigit() or int(count) < 1:
        return None
    # Python 3.6 does not detect the family.
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM, 0, 3)
    family = sock.getsockopt(socket.SOL_SOCKET, getattr(socket, "SO_DOMAIN", 39))
    if family != socket.AF_INET6:
        sock = socket.socket(family, socket.SOCK_STREAM, 0, sock.detach())
    sock.set_inheritable(False)
    return sock


def _make_server(console: Console, listen: str, port: int) -> Server:
    if listen:
        family = socket.AF_INET6 if ":" in listen else socket.AF_INET
        return Server(console, (listen, port), family)
    try:
        return Server(console, ("::", port), socket.AF_INET6)
    except OSError:
        return Server(console, ("0.0.0.0", port), socket.AF_INET)


def main() -> int:
    """Run the web console until SIGTERM."""
    syslog.openlog("grommunio-cui-web", syslog.LOG_PID, syslog.LOG_DAEMON)
    if os.geteuid() != 0:
        print("The web console has to run as root.", file=sys.stderr)
        return 1
    inherited = _inherited()
    if inherited is not None:
        port = inherited.getsockname()[1]
    else:
        port = int(os.environ.get("CUI_WEB_PORT", web.PORT))
    os.makedirs(web.RUN_DIR, mode=0o700, exist_ok=True)
    os.chmod(web.RUN_DIR, 0o700)
    console = Console(port)
    try:
        console.certificates.context()
    except (OSError, ssl.SSLError, ValueError, ImportError) as exc:
        log("The web console cannot start: %s" % exc, syslog.LOG_ERR)
        return 1
    try:
        if inherited is not None:
            server = Server(console, inherited.getsockname(), inherited.family, inherited)
        else:
            server = _make_server(console, os.environ.get("CUI_WEB_LISTEN", ""), port)
    except OSError as exc:
        log("Cannot listen on port %d: %s" % (port, exc), syslog.LOG_ERR)
        return 1
    console.write_info()

    def stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    for task in (console.housekeeping, console.watchdog):
        threading.Thread(target=task, daemon=True).start()
    log("Web console listening on port %d (%s certificate)"
        % (port, console.certificates.kind))
    _notify("READY=1")
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        _notify("STOPPING=1")
        server.server_close()
        try:
            os.unlink(web.SERVER_FILE)
        except OSError:
            pass
    # The session host and its CUI run on; a restarted server takes them over.
    return 0
