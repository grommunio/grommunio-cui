# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Package repository and system update."""
import subprocess

import urwid

from cui import distro, repo, util
from cui.ui import widgets
from cui.ui.pages import base

_ = util.init_localization()


class Software(base.Page):
    """Choose the grommunio repository and update the system."""

    key = "software"

    def __init__(self, app):
        super().__init__(app)
        # What the user has entered so far; survives a rebuild of the form.
        self._draft = None

    def label(self) -> str:
        return _("Repository & updates")

    def intro(self) -> str:
        return _("Source of the grommunio packages and system updates.")

    def leave(self) -> None:
        self._draft = None

    def body(self) -> list:
        if self._draft is None:
            channel, user, password = repo.current()
            self._draft = {"channel": channel, "user": user, "password": password}
        supported = self._draft["channel"] == "supported"
        group = []
        rows = [
            widgets.highlight(widgets.Radio(
                group, _('Use "community" repository'), not supported,
                lambda state: state and self._switch("community"))),
            widgets.highlight(widgets.Radio(
                group, _('Use "supported" repository'), supported,
                lambda state: state and self._switch("supported"))),
            urwid.Divider(),
        ]
        self._user = self._password = None
        if supported:
            # Credentials only matter for the subscription repository.
            self._user = widgets.Field(_("Username"), self._draft["user"])
            self._password = widgets.Field(_("Password"), self._draft["password"],
                                           mask="*", on_submit=self._save)
            rows += [self._user, self._password]
        rows.append(
            widgets.buttons(widgets.Button(_("Save"), self._save, "primary")))
        return [
            widgets.Card(rows, _("Repository")),
            widgets.Card([
                widgets.line(("muted", _(
                    "Executes the system package manager for the installation of "
                    "newer component versions."))),
                urwid.Divider(),
                widgets.buttons(
                    widgets.Button(_("Update the system"), self._update)),
            ], _("Updates")),
        ]

    def _remember(self) -> None:
        if self._user is not None:
            self._draft["user"] = self._user.value.strip()
            self._draft["password"] = self._password.value

    def _switch(self, channel: str) -> None:
        self._remember()
        self._draft["channel"] = channel
        self.reload()

    def _save(self) -> None:
        self._remember()
        draft = dict(self._draft)
        if draft["channel"] == "supported":
            self._user.set_error("" if draft["user"] else _("Enter the username."))
            self._password.set_error(
                "" if draft["password"] else _("Enter the password."))
            if not draft["user"] or not draft["password"]:
                return

        def done(result, error):
            ok, message = result if result else (False, str(error))
            if ok:
                self.app.notify(message)
                self._draft = None
                self.reload()
            else:
                self.app.fail(_("Software repository selection"), message)

        self.app.run_task(
            _("One moment, please ..."),
            lambda progress: repo.apply(draft["channel"], draft["user"],
                                        draft["password"], progress),
            done)

    def _update(self) -> None:
        refresh = distro.pkg_refresh_cmd()
        update = distro.pkg_update_cmd()
        if not refresh or not update:
            self.app.fail(_("System update"), _(
                "No supported package manager (zypper, dnf, apt-get) was found."))
            return

        def run():
            print("\n \033[36m▼\033[0m",
                  _("Please wait while %s is invoked.") % refresh[0], "\n",
                  flush=True)
            subprocess.run(refresh, check=False)
            if self.app.interrupted:
                print("\n", _("The update has been cancelled."))
            else:
                subprocess.run(update, check=False)
            input("\n \033[36m▼\033[0m " + _("Press ENTER to return to the CUI."))

        self.app.suspend(run)
