# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Hostname page."""
import re

import urwid

from cui import localetime, status, util
from cui.ui import widgets
from cui.ui.pages import base

_ = util.init_localization()

_LABEL = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?$")


def validate(name: str) -> str:
    """Return an error message for an invalid hostname, or ''."""
    if not name:
        return _("The hostname must not be empty.")
    if len(name) > 253:
        return _("The hostname must not exceed 253 characters.")
    for label in name.split("."):
        if not 1 <= len(label) <= 63:
            return _("Each hostname label must be 1 to 63 characters long.")
        if not _LABEL.match(label):
            return _("Hostname labels may only contain letters, digits and "
                     "hyphens, and must not start or end with a hyphen.")
    return ""


class Hostname(base.Page):
    """Set the system hostname through hostnamectl."""

    key = "hostname"

    def label(self) -> str:
        return _("Hostname")

    def intro(self) -> str:
        return _("Enter the system hostname. Letters, digits, hyphens and "
                 "dots are allowed.")

    def body(self) -> list:
        stored = localetime.get_hostname()
        current = status.hostname()
        rows = []
        if not stored:
            # The name in effect came from DHCP or the installer; offer it as
            # the starting point instead of an empty input.
            rows += [widgets.line(("warn", _(
                "No hostname has been set yet. The current name is temporary."))),
                     urwid.Divider()]
        self._field = widgets.Field(_("Hostname"), stored or current,
                                    on_submit=self._save)
        rows += [
            self._field,
            widgets.buttons(widgets.Button(_("Save"), self._save, "primary")),
        ]
        return [widgets.Card(rows)]

    def _save(self) -> None:
        name = self._field.value.strip()
        problem = validate(name)
        self._field.set_error(problem)
        if problem:
            return

        def work(_progress):
            if not localetime.set_hostname(name):
                return _("Failed to set the hostname.")
            # `hostname -f` (grommunio-setup's FQDN) needs an /etc/hosts entry.
            if not localetime.set_hosts_entry(name):
                return _("Hostname set, but /etc/hosts could not be updated.")
            return ""

        def done(message, error):
            if error is not None or message:
                self.app.fail(_("Hostname"), message or str(error))
            else:
                self.app.notify(_("Hostname set to %s.") % name)
            self.reload()

        self.app.run_task(_("Setting hostname"), work, done)
