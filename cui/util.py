# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2021-2026 grommunio GmbH
"""The module contains all cui utilities/functions"""
import cffi
import gettext
import grp
import os
import pwd
import subprocess
import time
import unicodedata
from pathlib import Path
import locale
import socket
import shlex
from typing import Iterable, List, Optional, Set, Tuple, Union
from datetime import datetime
import re

import psutil

from cui import distro as _distro
from cui.classes import parser as _parser


def _(msg):
    """Dummy func"""
    return msg


def local_locale_dir():
    """The catalogs next to the code, or None."""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "locale")
    return path if os.path.exists(os.path.join(path, "de/LC_MESSAGES/cui.mo")) else None


# The code points the console font can show; None where any can be shown.
_font = None  # type: Optional[Set[int]]


def _catalog_fits() -> bool:
    """Whether the console font has every letter of the catalog in use."""
    if _font is None:
        return True
    name = locale.setlocale(locale.LC_MESSAGES)
    if name in ("C", "POSIX") or name.startswith("C."):
        return True
    # gettext prefers the list in LANGUAGE to the locale.
    languages = [lang for lang in os.environ.get("LANGUAGE", "").split(":") if lang]
    catalog = gettext.translation("cui", local_locale_dir(),
                                  languages=languages or [name], fallback=True)
    texts = getattr(catalog, "_catalog", {})
    return all(ord(char) in _font
               for msgid, text in texts.items() if msgid and isinstance(text, str)
               for char in text if char.isalpha())


def message_language() -> str:
    """Language of the messages shown, such as "tr"; empty for English."""
    name = locale.setlocale(locale.LC_MESSAGES)
    if name in ("C", "POSIX") or name.startswith("C."):
        return ""
    first = next((lang for lang in os.environ.get("LANGUAGE", "").split(":") if lang), name)
    return re.split(r"[_.@]", first)[0]


def upper(text: str) -> str:
    """text in capitals by the rules of the language of the messages."""
    language = message_language()
    if language in ("tr", "az"):
        text = text.replace("i", "\u0130")
    text = text.upper()
    if language == "el":
        # Greek capitals go without accents.
        text = unicodedata.normalize("NFC", "".join(
            char for char in unicodedata.normalize("NFD", text) if char != "\u0301"))
    return text


def limit_to_font(font: Optional[Set[int]]) -> None:
    """Translate only into languages whose letters font, the code points of
    the console font, has; the others stay English. None lifts the limit."""
    global _font  # pylint: disable=global-statement
    _font = font
    init_localization()


def init_localization(language: Union[str, str, Iterable[Union[str, str]], None] = ''):
    """Initialize localisation"""
    try:
        locale.setlocale(locale.LC_ALL, language)
    except locale.Error:
        # E.g. an SSH client that forwards a locale this system lacks.
        locale.setlocale(locale.LC_ALL, "C")
    if not _catalog_fits():
        # The letters would be blanks on the console.
        locale.setlocale(locale.LC_MESSAGES, "C")
    try:
        locale.bindtextdomain('cui', local_locale_dir())
        locale.textdomain('cui')
        return locale.gettext
    except (OSError, AttributeError):
        def _(msg):
            """
            Function for tagging text for translations.
            """
            return msg
        return _


_ = init_localization()


def adopt_locale(lang: str) -> None:
    """Make lang the language of the running process after a system change."""
    # SUSE only: /etc/sysconfig/language has a ROOT_USES_LANG flag we want set
    # so root sees the localized UI. On other distros that file doesn't exist
    # and locale is handled entirely through /etc/locale.conf, which is fine.
    langfile = _distro.get_suse_language_path()
    if langfile:
        try:
            config = _parser.ConfigParser(infile=langfile)
            config['ROOT_USES_LANG'] = '"yes"'
            config.write()
        except OSError:
            pass
    for name in ("LANGUAGE", "LC_ALL", "LC_MESSAGES"):
        os.environ.pop(name, None)
    os.environ["LANG"] = lang
    init_localization(lang)


def get_distribution_level():
    """Return the distribution version string from os-release.

    Kept for backwards compatibility; new code should use cui.distro.
    """
    return _distro.get_distro_version() or "16.0"


def get_repo_url(user: str = None, password: str = None):
    """Return the repository url for the running distribution."""
    channel = "supported" if (user and password) else "community"
    url = _distro.get_repo_baseurl(channel=channel, user=user, password=password)
    # `?ssl_verify=no` is only meaningful to zypper, but harmless elsewhere.
    return f"{url}?ssl_verify=no" if "?" not in url else url


def check_if_gradmin_exists():
    exe = "/usr/sbin/grommunio-admin"
    if Path(exe).exists():
        return True
    return False


def _shadow_field(user: str):
    """user's password field in /etc/shadow (first entry, as PAM reads it), or None."""
    try:
        with open("/etc/shadow", encoding="utf-8", errors="replace") as file_handle:
            for line in file_handle:
                parts = line.rstrip("\n").split(":")
                if len(parts) > 1 and parts[0].strip() == user:
                    return parts[1].strip()
    except OSError:
        pass
    return None


def check_if_password_is_set(user):
    """True if user's password field in /etc/shadow is not empty ("!" and "*" count)."""
    return bool(_shadow_field(user))


def password_state(user: str = "root") -> str:
    """'set', 'locked' ("!..." or "*", as on sudo systems) or 'none' (empty or unknown)."""
    field = _shadow_field(user)
    if not field:
        return "none"
    if field.startswith(("!", "*")):
        return "locked"
    return "set"


# Groups that get root through sudo.
ADMIN_GROUPS = ("wheel", "sudo", "admin")


def may_administer(user: str) -> bool:
    """True for root, and for members of ADMIN_GROUPS if root's password is locked."""
    if user == "root":
        return True
    # wheel grants no root rights on openSUSE.
    if password_state("root") != "locked":
        return False
    try:
        entry = pwd.getpwnam(user)
        groups = os.getgrouplist(user, entry.pw_gid)
    except (KeyError, OSError):
        return False
    for gid in groups:
        try:
            if grp.getgrgid(gid).gr_name in ADMIN_GROUPS:
                return True
        except KeyError:
            continue
    return False


def pam_available() -> bool:
    """False if python3-pamela is missing, so that nobody can log in."""
    try:
        import pamela  # noqa: F401 pylint: disable=import-outside-toplevel,unused-import
    except ImportError:
        return False
    return True


def authenticate_user(username: str, password: str, service: str = "login") -> bool:
    """
    Authenticates username against password on service.

    :param username: The user to authenticate.
    :param password: Tge password in clear.
    :param service: PAM service to use. "login" is default.
    :return: True on success, False if not.
    """
    try:
        # Not packaged everywhere.
        import pamela  # pylint: disable=import-outside-toplevel
    except ImportError:
        import syslog  # pylint: disable=import-outside-toplevel
        syslog.syslog(syslog.LOG_ERR, "python3-pamela is not installed; "
                      "nobody can log in")
        return False
    try:
        pamela.authenticate(username, password, service)
        return True
    except pamela.PAMError:
        return False


def get_os_release() -> Tuple[str, str]:
    """Return os release"""
    osr: Path = Path("/etc/os-release")
    name: str = _("No name found")
    version: str = _("No version detectable")
    try:
        with osr.open("r", encoding="utf-8") as file_handle:
            for line in file_handle:
                key, _sep, value = line.strip().partition("=")
                if key == "NAME":
                    name = value
                elif key == "VERSION":
                    version = value
                elif key == "VERSION_ID" and version == _("No version detectable"):
                    # Tumbleweed has no VERSION.
                    version = value
    except OSError:
        pass
    return name.strip('"'), version.strip('"')


def get_first_ip_not_localhost() -> str:
    """Return first IP that is not localhost"""
    for ip_addr in get_ip_list():
        if not ip_addr.strip().startswith("127."):
            return ip_addr.strip()
    return ""


def get_ip_list() -> List[str]:
    """Return list of IPs on this computer"""
    ret_val: List[str] = []
    addrs = psutil.net_if_addrs()
    for _, addrlist in addrs.items():
        for addr in addrlist:
            if addr.family == socket.AF_INET:
                ret_val.append(addr.address)
    return ret_val


def get_last_login_time():
    """Return last login time of root as string; empty if unknown."""
    last_login = [""]
    bld = cffi.FFI()

    @bld.callback("int(void *, int, char **, char **)")
    def cb(llptr, argc, argv, _2):
        if argc < 3:
            return 0
        if bld.string(argv[2]).decode() != "root":
            return 0
        ts = int(int(bld.string(argv[3]).decode()) / 1000000)
        bld.from_handle(llptr)[0] = datetime.fromtimestamp(ts).strftime("%FT%T")
        return 1

    try:
        bld.cdef("extern int wtmpdb_read_all_v2(const char *, int (*)(void *, int, char **, char **), void *, char **);")
        wtmpdb = bld.dlopen("libwtmpdb.so.0")
        wtmpdb.wtmpdb_read_all_v2(bld.NULL, cb, bld.new_handle(last_login), bld.NULL)
        return last_login[0]
    except Exception:
        pass

    last_login = ""
    try:
        with subprocess.Popen(
            ["last", "-1", "--time-format", "iso", "--nohostname", "root"],
            stderr=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
        ) as proc:
            res, _ = proc.communicate()
            out = bytes(res).decode()
            lines = out.splitlines()
        if len(lines) > 0:
            parts = re.split(r"\s+", lines[0])
            if len(parts) > 2:
                last_login = parts[2].strip()
    except OSError:
        last_login = ""
    return last_login


def get_load():
    """Return current average load"""
    try:
        with open("/proc/loadavg", "r", encoding="utf-8") as file_handle:
            out = file_handle.read()
        lines = out.splitlines()
    except OSError:
        lines = []
    load_1min = 0
    load_5min = 0
    load_15min = 0
    if len(lines) > 0:
        parts = lines[0].split()
        if len(parts) > 1:
            load_1min = float(parts[0].strip())
            load_5min = float(parts[1].strip())
            load_15min = float(parts[2].strip())
    return load_1min, load_5min, load_15min


def get_hr(formatbytes, suffix="B", factor=1024):
    """
    Scale formatbytes to its human readable format

    e.g:
        1253656 => '1.20MB'
        1253656678 => '1.17GB'
    """
    for unit in ["", "K", "M", "G", "T", "P"]:
        if formatbytes < factor:
            return f"{formatbytes:.2f} {unit}{suffix}"
        formatbytes /= factor
    return f"{formatbytes:.2f} {suffix}"


def fast_tail(file: str, line_count: int = 0) -> List[str]:
    """Fast mini tail"""
    assert line_count >= 0, "Line count n must be greater equal 0."
    pos: int = line_count + 1
    lines: List[str] = []
    fname: Path = Path(file)
    with fname.open("r", encoding="utf-8") as file_handle:
        while len(lines) <= line_count:
            try:
                file_handle.seek(-pos, 2)
            except IOError:
                file_handle.seek(0)
                break
            finally:
                lines = list(file_handle)
            pos *= 2
    return [line.strip() for line in lines[-line_count:]]


def lineconfig_read(file):
    """Read file to items dictionary. lineconfig,
    does NOT recognize quotes and backslashes."""
    items = {}
    try:
        with open(file, "r", encoding="utf-8") as file_handle:
            for line in file_handle:
                key, value = line.partition("=")[::2]
                if "=" in line:
                    new_value = value.strip()
                else:
                    new_value = None
                items[key.strip()] = new_value
    except IOError:
        pass
    return items


def lineconfig_write(file, items):
    """Write items to file"""
    with open(file, "w", encoding="utf-8") as file_handle:
        for key in items:
            file_handle.write(key)
            if items[key] is not None:
                file_handle.write("=")
                file_handle.write(items[key])
            file_handle.write("\n")


def minishell_read(file):
    """Read file to items dictionary. minishell is like lineconfig,
    but must recognize quotes and backslashes."""
    items = {}
    try:
        with open(file, "r", encoding="utf-8") as file_handle:
            for line in file_handle:
                if line.strip()[0:1] == "#":
                    continue
                res = shlex.split(line.rstrip('\n'))
                if len(res) < 1:
                    continue
                res = res[0].partition("=")
                if len(res) != 3:
                    continue
                items[res[0]] = res[2]
    except IOError:
        pass
    return items


def minishell_write(file, items):
    """Write items to file"""
    with open(file, "w", encoding="utf-8") as file_handle:
        for key in items:
            file_handle.write(key)
            if items[key] is not None:
                file_handle.write("=")
                file_handle.write(shlex.quote(items[key]))
            file_handle.write("\n")


def get_current_kbdlayout():
    """Return current keyboard layout.

    /etc/vconsole.conf is the systemd-standard location and is honored by
    systemd-vconsole-setup on every supported distribution. If localectl is
    available we prefer it, since it always reflects the running state.
    """
    try:
        from cui import localetime as _localetime  # local import to avoid cycles
        layout = _localetime.get_current_keymap()
        if layout:
            return layout
    except Exception:
        pass
    items = minishell_read("/etc/vconsole.conf")
    return items.get("KEYMAP", "us").strip('"')


def set_kbdlayout(layout: str) -> bool:
    """Set and persist the console keyboard layout.

    Prefers localectl (works on every supported distro). Falls back to
    editing /etc/vconsole.conf directly and triggering the systemd unit so
    the system stays usable even if localectl is missing.
    """
    from cui import localetime as _localetime  # local import to avoid cycles
    if _localetime.set_keymap(layout):
        return True
    file = "/etc/vconsole.conf"
    try:
        var = minishell_read(file)
        var["KEYMAP"] = layout
        minishell_write(file, var)
        return subprocess.run(
            ["systemctl", "restart", "systemd-vconsole-setup"],
            check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ).returncode == 0
    except OSError:
        return False


def reset_system_passwd(new_pw: str) -> bool:
    """Reset the system password."""
    if new_pw:
        if new_pw != "":
            with subprocess.Popen(
                ["passwd"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ) as proc:
                proc.stdin.write(f"{new_pw}\n{new_pw}\n".encode())
                proc.stdin.flush()
                i = 0
                while i < 10 and proc.poll() is None:
                    time.sleep(0.1)
                    i += 1
                proc.terminate()
                proc.kill()
                return proc.returncode == 0
    return False


def reset_aapi_passwd(new_pw: str) -> Tuple[bool, str]:
    """Reset admin-API password. Returns whether that worked and, if it did
    not, the last thing grommunio-admin had to say about it."""
    if not new_pw:
        return False, ""
    exe = None
    for candidate in ("/usr/sbin/grommunio-admin", "/usr/bin/grommunio-admin",
                      "/usr/sbin/grammm-admin"):
        if Path(candidate).exists():
            exe = candidate
            break
    if exe is None:
        return False, ""
    try:
        # The password is fed through stdin rather than argv: /proc/<pid>/cmdline
        # is world readable, so any local account could read it off the process
        # list while the command runs.
        with subprocess.Popen(
            [exe, "passwd", "--password-stdin"],
            stdin=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdout=subprocess.PIPE,
        ) as proc:
            said = proc.communicate(f"{new_pw}\n".encode())[0]
            if proc.returncode == 0:
                return True, ""
            lines = said.decode(errors="replace").strip().splitlines()
            return False, lines[-1].strip() if lines else ""
    except OSError as exc:
        return False, str(exc)
