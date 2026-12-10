# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""State of the appliance, as summarised on the overview page."""
import ipaddress
import os
import platform
import socket
import subprocess
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import psutil

from cui import util

_ = util.init_localization()

OK = "ok"
TODO = "todo"
HINT = "hint"


class Check:
    """One line of the setup status."""

    def __init__(self, key: str, label: str, state: str, detail: str):
        self.key = key
        self.label = label
        self.state = state
        self.detail = detail


def _port_open(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(1)
            return sock.connect_ex(("127.0.0.1", port)) == 0
    except OSError:
        return False


def time_synchronized() -> bool:
    """True if the system clock is kept in sync by a time service."""
    try:
        out = subprocess.run(
            ["timedatectl", "show", "--property=NTPSynchronized", "--value"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=False, timeout=5,
        ).stdout.decode(errors="replace").strip()
    except (OSError, subprocess.SubprocessError):
        return False
    return out == "yes"


def setup_done() -> bool:
    """True once grommunio-setup has completed."""
    return os.path.isfile("/etc/grommunio-common/setup_done") \
        or os.path.isfile("/etc/grammm/setup_done")


def addresses() -> List[Tuple[str, str]]:
    """Return (address, interface) of all addresses reachable from outside."""
    found_v4 = []  # type: List[Tuple[str, str]]
    found_v6 = []  # type: List[Tuple[str, str]]
    for name, entries in sorted(psutil.net_if_addrs().items()):
        if name == "lo":
            continue
        for entry in entries:
            if entry.family == socket.AF_INET:
                if not entry.address.startswith("127."):
                    found_v4.append((entry.address, name))
            elif entry.family == socket.AF_INET6:
                plain = entry.address.split("%")[0]
                try:
                    if ipaddress.IPv6Address(plain).is_link_local:
                        continue
                except ValueError:
                    continue
                found_v6.append((plain, name))
    return found_v4 + found_v6


def hostname() -> str:
    return platform.uname().node


def collect() -> List[Check]:
    """Evaluate every step needed for a working grommunio installation."""
    checks = []
    state = util.password_state("root")
    if state == "set":
        checks.append(Check("password", _("System password"), OK, _("set")))
    elif state == "locked":
        # Normal on sudo systems.
        checks.append(Check("password", _("System password"), HINT, _("disabled")))
    else:
        checks.append(Check("password", _("System password"), TODO, _("not set")))
    found = addresses()
    checks.append(Check(
        "network", _("Network"), OK if found else TODO,
        found[0][0] if found else _("no address")))
    node = hostname()
    local = node.lower().startswith("localhost")
    checks.append(Check(
        "hostname", _("Hostname"), HINT if local else OK,
        _("%s is not recommended") % node if local else node))
    synced = time_synchronized()
    checks.append(Check(
        "time", _("Time synchronization"), OK if synced else HINT,
        _("synchronized") if synced else _("not synchronized")))
    done = setup_done()
    checks.append(Check(
        "setup", _("grommunio setup"), OK if done else TODO,
        _("completed") if done else _("not run yet")))
    web = _port_open(8080)
    checks.append(Check(
        "web", _("Web server"), OK if web else TODO,
        _("running") if web else _("not running")))
    admin = util.check_if_gradmin_exists()
    checks.append(Check(
        "admin", _("Administration tools"), OK if admin else TODO,
        _("installed") if admin else _("not installed")))
    return checks


def next_step(checks: List[Check]) -> Optional[str]:
    """Return the key of the first check the operator should take care of."""
    states = {check.key: check.state for check in checks}
    for key in ("password", "network", "hostname", "setup"):
        if states.get(key) == OK or (key == "password" and states.get(key) == HINT):
            continue
        return key
    return None


def access_urls() -> List[Tuple[str, str]]:
    """Return (URL, interface) pairs of the administration web interface."""
    urls = [("https://%s:8443/" % hostname(), "")]
    for address, name in addresses():
        host = "[%s]" % address if ":" in address else address
        urls.append(("https://%s:8443/" % host, name))
    return urls


def _cpu_model() -> str:
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.lower().startswith("model name"):
                    return " ".join(line.split(":", 1)[1].split())
    except (OSError, IndexError):
        pass
    return platform.uname().machine


def static_facts() -> Dict[str, str]:
    """Facts about the machine that do not change while the UI runs."""
    name, version = util.get_os_release()
    uname = platform.uname()
    boot = datetime.fromtimestamp(psutil.boot_time())
    return {
        "host": uname.node,
        "os": "%s %s" % (name, version),
        "kernel": uname.release,
        "cpu": "%d x %s" % (psutil.cpu_count() or 1, _cpu_model()),
        "boot": boot.strftime("%Y-%m-%d %H:%M"),
        "login": str(util.get_last_login_time()).replace("T", " "),
    }


def memory() -> Tuple[int, int]:
    """Return (used, total) memory in bytes."""
    mem = psutil.virtual_memory()
    return mem.total - mem.available, mem.total
