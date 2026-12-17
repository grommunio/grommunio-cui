# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Terminal and power pages."""
import os

import urwid

from cui import util
from cui.ui import widgets
from cui.ui.pages import base

_ = util.init_localization()


class Terminal(base.Page):
    """Drop to a root shell."""

    key = "terminal"

    def label(self) -> str:
        return _("Terminal")

    def intro(self) -> str:
        return _("Starts terminal for advanced system configuration.")

    def body(self) -> list:
        return [widgets.Card([
            widgets.line(("muted", _(
                "To return to the CUI, issue the `exit` command."))),
            urwid.Divider(),
            widgets.buttons(
                widgets.Button(_("Open terminal"), self._open, "primary")),
        ])]

    def _open(self) -> None:
        def shell():
            print("\n \033[36m▼\033[0m",
                  _("To return to the CUI, issue the `exit` command."), "\n",
                  flush=True)
            # We have no environment, so su is needed rather than a bare
            # shell to get a proper PAM session, $HOME and so on.
            os.system("/usr/bin/su -l")

        self.app.suspend(shell)


class Power(base.Page):
    """Reboot, power off, and leaving the UI."""

    key = "power"

    def label(self) -> str:
        return _("Power")

    def intro(self) -> str:
        return _("Restart or power off this system.")

    def body(self) -> list:
        items = [widgets.Button(_("Reboot"), self._reboot),
                 widgets.Button(_("Shutdown"), self._shutdown)]
        if not self.app.is_service:
            items.append(widgets.Button(_("Exit"), self.app.quit))
        return [widgets.Card([widgets.buttons(*items)])]

    def _reboot(self) -> None:
        self.app.confirm(
            _("Reboot"), _("The system will restart now."), _("Reboot"),
            lambda: self.app.leave(lambda: os.system("reboot")), danger=True)

    def _shutdown(self) -> None:
        self.app.confirm(
            _("Shutdown"), _("The system will shut down and power off."),
            _("Shutdown"),
            lambda: self.app.leave(lambda: os.system("poweroff")), danger=True)
