# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Setup wizard page."""
import subprocess
from pathlib import Path
from typing import Optional

import urwid

from cui import status, util
from cui.ui import widgets
from cui.ui.pages import base

_ = util.init_localization()

_CANDIDATES = ("/usr/sbin/grommunio-setup", "/usr/bin/grommunio-setup",
               "/usr/sbin/grammm-setup")


def _executable() -> Optional[str]:
    for candidate in _CANDIDATES:
        if Path(candidate).exists():
            return candidate
    return None


class Setup(base.Page):
    """Launch grommunio-setup on the plain terminal."""

    key = "setup"

    def label(self) -> str:
        return _("Setup wizard")

    def intro(self) -> str:
        return _("Executes the grommunio-setup script for the initial configuration of "
                 "grommunio databases, TLS certificates, services and the administration "
                 "web user interface.")

    def body(self) -> list:
        done = status.setup_done()
        state = ("good", _("completed")) if done else ("warn", _("not run yet"))
        rows = [widgets.info(_("Status"), state), urwid.Divider()]
        if _executable() is None:
            rows.append(widgets.line(
                ("warn", _("grommunio-setup is not installed."))))
        else:
            label = _("Run setup wizard again") if done else _("Start setup wizard")
            rows.append(widgets.buttons(widgets.Button(label, self._run, "primary")))
        return [widgets.Card(rows)]

    def _run(self) -> None:
        exe = _executable()
        if exe is None:
            return
        self.app.suspend(lambda: subprocess.run([exe], check=False))
        self.reload()
