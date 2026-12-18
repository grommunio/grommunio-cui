# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""The grommunio package repository: read, verify and write its setup."""
import os
import re
import stat
import subprocess
import syslog
import tempfile
from pathlib import Path
from typing import Callable, Optional, Tuple

try:
    import requests
except ImportError:  # requests is optional; only this module uses it
    requests = None

from cui import distro, util
from cui.classes import parser

_ = util.init_localization()

KEY_URL = "https://download.grommunio.com/RPM-GPG-KEY-grommunio"
# The subscription credentials as grommunio-admin and grommunio-repo keep them.
LICENSE_CREDENTIALS = "/etc/grommunio-admin-common/license/credentials.txt"
_BASEURL = re.compile(
    r"https?://([^:/@]*):?([^@/]*)@?download\.grommunio\.com/(community|supported)/")


_APT_SOURCES = "/etc/apt/sources.list"
_APT_PARTS = "/etc/apt/sources.list.d"


def _apt_text(path: str) -> str:
    """The active entries of an apt source file (one-line or deb822 format)."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return ""
    if not path.endswith(".sources"):
        return "\n".join(line for line in text.splitlines()
                         if line.strip() and not line.lstrip().startswith("#"))
    stanzas = []
    for stanza in re.split(r"\n\s*\n", text):
        lines = [line for line in stanza.splitlines() if not line.lstrip().startswith("#")]
        enabled = [line.split(":", 1)[1].strip().lower() for line in lines
                   if line.lower().startswith("enabled:")]
        # What apt takes for false.
        if not enabled or not (enabled[0] in ("no", "false", "off", "disable", "without")
                               or (enabled[0].isdigit() and int(enabled[0]) == 0)):
            stanzas.append("\n".join(lines))
    return "\n\n".join(stanzas)


def other_apt_sources() -> list:
    """Other apt source files for grommunio's repository, e.g. from grommunio-setup."""
    ours = distro.get_repo_file_path()
    paths = [_APT_SOURCES]
    try:
        paths += sorted(str(path) for path in Path(_APT_PARTS).iterdir()
                        if path.suffix in (".list", ".sources"))
    except OSError:
        pass
    return [path for path in paths
            if path != ours and "download.grommunio.com" in _apt_text(path)]


def current() -> Tuple[str, str, str]:
    """Return (channel, user, password) of the configured repository."""
    repofile = distro.get_repo_file_path()
    text = ""
    try:
        if distro.is_debian_family():
            text = _apt_text(repofile)
            for other in other_apt_sources():
                text += "\n" + _apt_text(other)
        else:
            config = parser.ConfigParser(infile=repofile)
            if config.get("grommunio"):
                text = config["grommunio"].get("baseurl", "")
    except Exception:  # pylint: disable=broad-except
        text = ""
    match = _BASEURL.search(text or "")
    if not match:
        return "community", "", ""
    user, password, channel = match.groups()
    return channel, user, password


def probe(channel: str, user: str = "", password: str = "") -> int:
    """HTTP status of the repository's index on the download server, 0 if unreachable."""
    base = distro.get_repo_baseurl(channel=channel, user=user,
                                   password=password).rstrip("/")
    if distro.is_debian_family():
        # Standard apt layout: dists/<suite>/Release, the suite being the
        # last path segment of the base URL (e.g. Debian_13).
        url = "%s/dists/%s/Release" % (base, base.split("/")[-1])
    else:
        url = "%s/repodata/repomd.xml" % base
    # Pass the credentials via auth= rather than inside the URL.
    url = re.sub(r"(https?://)[^@/]+@", r"\1", url)
    try:
        return requests.get(url, auth=(user, password) if user else None,
                            timeout=10).status_code
    except requests.RequestException:
        return 0


def _license_credentials():
    """(text, stat) of LICENSE_CREDENTIALS, or (None, None) unless it is a regular file."""
    try:
        # Not through a symlink, and without waiting on a pipe.
        handle = os.open(LICENSE_CREDENTIALS, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None, None
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode):
            return None, None
        return os.read(handle, 4096).decode("utf-8", "replace"), info
    except OSError:
        return None, None
    finally:
        os.close(handle)


def store_license_credentials(user: str, password: str) -> None:
    """Keep the subscription credentials in LICENSE_CREDENTIALS, one line
    "user:password" as grommunio-admin writes it, for grommunio-admin and
    grommunio-repo. Nothing happens without grommunio-admin, which owns the
    folder; an existing file keeps its owner and mode."""
    folder = os.path.dirname(LICENSE_CREDENTIALS)
    if not user or not os.path.isdir(folder):
        return
    if ":" in user + password:
        syslog.syslog(syslog.LOG_WARNING, "Subscription credentials with a colon "
                      "cannot be kept in %s" % LICENSE_CREDENTIALS)
        return
    text = "%s:%s" % (user, password)
    old, info = _license_credentials()
    if old is not None and old.strip() == text:
        return
    temporary = None
    try:
        owner = info if info is not None else os.stat(folder)
        mode = info.st_mode & 0o777 if info is not None else 0o640
        # The folder is not root's, so a new file takes the place of whatever is there.
        handle, temporary = tempfile.mkstemp(dir=folder, prefix=".credentials.")
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
            os.fchown(handle, owner.st_uid, owner.st_gid)
            os.fchmod(handle, mode)
        os.replace(temporary, LICENSE_CREDENTIALS)
    except OSError as exc:
        syslog.syslog(syslog.LOG_WARNING, "Cannot write %s: %s" % (LICENSE_CREDENTIALS, exc))
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def credentials_valid(user: str, password: str) -> bool:
    """Ask the download server whether the subscription credentials work."""
    return probe("supported", user, password) == 200


def apply(channel: str, user: str = "", password: str = "",
          progress: Optional[Callable[[str], None]] = None) -> Tuple[bool, str]:
    """Switch to channel ('community' or 'supported').

    Writes the repository file, installs the signing key and refreshes the
    package metadata. Returns success and a message for the operator.
    """
    failed = _("Software repository selection has not been updated. "
               "Something went wrong while importing key file.")
    if requests is None:
        return False, _('The "requests" Python package is required to download '
                        'the repository key but is not installed.')
    if channel != "supported":
        user = password = ""
    if distro.is_debian_family():
        others = other_apt_sources()
        if others:
            # apt refuses two entries with different keys.
            return False, _(
                "The grommunio repository is already set up in %s. Change it "
                "there.") % ", ".join(others)
    answer = probe(channel, user, password)
    if answer == 0:
        return False, _("download.grommunio.com cannot be reached.")
    if answer == 404:
        return False, _("grommunio publishes no packages for this version of the "
                        "operating system (%s).") % distro.get_repo_baseurl(channel)
    if channel == "supported" and answer in (401, 403):
        return False, _('Please check the credentials for "supported"'
                        '-version or use "community"-version.')
    if answer != 200:
        return False, _("download.grommunio.com answered with HTTP status %d; "
                        "try again later.") % answer
    if channel == "supported":
        # The download server has just accepted them.
        store_license_credentials(user, password)
    url = util.get_repo_url(user or None, password or None)
    if not url.startswith("http"):
        url = "https://%s" % url
    repofile = distro.get_repo_file_path()
    keyfile = distro.get_keyfile_destination()

    if not distro.is_debian_family():
        try:
            config = parser.ConfigParser(infile=repofile)
            before = parser.ConfigParser(infile=repofile)
        except Exception:  # pylint: disable=broad-except
            config = None
        if config is not None:
            if not config.get("grommunio"):
                config["grommunio"] = {}
                config["grommunio"]["name"] = "grommunio"
                config["grommunio"]["enabled"] = 1
                config["grommunio"]["autorefresh"] = 1
            config["grommunio"]["baseurl"] = url
            config["grommunio"]["type"] = "rpm-md"
            try:
                config.write()
            except OSError as exc:
                return False, _("Failed to write repo file %(path)s: %(err)s") % {
                    "path": repofile, "err": str(exc)}
            if config == before:
                return True, _("The repo file has not been changed.")

    if progress is not None:
        progress(_("Fetching GPG-KEY file and refreshing "
                   "repositories. This may take a while ..."))
    try:
        response = requests.get(KEY_URL, timeout=30)
    except requests.RequestException:
        return False, _("Could not download the grommunio GPG key from %s.") % KEY_URL
    if response.status_code != 200:
        return False, failed
    try:
        Path(keyfile).parent.mkdir(parents=True, exist_ok=True)
        with open(keyfile, "w", encoding="utf-8") as handle:
            handle.write(response.content.decode())
    except (OSError, ValueError) as exc:
        return False, _("Failed to write key file %(path)s: %(err)s") % {
            "path": keyfile, "err": str(exc)}

    if distro.is_debian_family():
        # apt has no ini file to update; the one-line file is written anew.
        body = distro.render_repo_file(baseurl=url, key_destination=keyfile)
        try:
            with open(repofile, "w", encoding="utf-8") as handle:
                handle.write(body)
        except OSError as exc:
            return False, _("Failed to write repo file %(path)s: %(err)s") % {
                "path": repofile, "err": str(exc)}

    import_cmd = distro.pkg_import_key_cmd(keyfile)
    if import_cmd:
        _run_quiet(import_cmd)
    refresh_cmd = distro.pkg_refresh_cmd()
    if refresh_cmd and _run_quiet(refresh_cmd) != 0:
        return False, _("The repository has been set up, but the package lists "
                        "could not be refreshed (%s).") % " ".join(refresh_cmd)
    return True, _("Software repository selection has been updated.")


def _run_quiet(command) -> Optional[int]:
    """Run command without output; return its exit status, None if it is missing."""
    try:
        return subprocess.run(command, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, check=False).returncode
    except OSError:
        return None
