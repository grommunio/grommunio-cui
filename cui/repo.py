# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""The grommunio package repository: read, verify and write its setup."""
import re
import subprocess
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
_BASEURL = re.compile(
    r"https?://([^:/@]*):?([^@/]*)@?download\.grommunio\.com/(community|supported)/")


def current() -> Tuple[str, str, str]:
    """Return (channel, user, password) of the configured repository."""
    repofile = distro.get_repo_file_path()
    text = ""
    try:
        if distro.is_debian_family():
            with open(repofile, "r", encoding="utf-8") as handle:
                text = handle.read()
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
