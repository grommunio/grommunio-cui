# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Password pages: system user root and the administration web interface."""
from typing import Tuple

import urwid

from cui import util
from cui.ui import widgets
from cui.ui.pages import base

_ = util.init_localization()


class _PasswordPage(base.Page):
    """Two masked inputs and a button."""

    def _apply(self, password: str) -> Tuple[bool, str]:
        """Set the password. Returns whether that worked and, if it did not
        and the reason is known, the reason."""
        raise NotImplementedError

    def _changed(self) -> str:
        """Notification after a successful change."""
        raise NotImplementedError

    def _form_rows(self) -> list:
        self._new = widgets.Field(_("New password"), mask="*",
                                  on_submit=self._to_repeat)
        self._repeat = widgets.Field(_("Repeat password"), mask="*",
                                     on_submit=self._save)
        return [
            self._new,
            self._repeat,
            widgets.buttons(
                widgets.Button(_("Change password"), self._save, "primary")),
        ]

    def _to_repeat(self) -> None:
        self.form.focus_on(self._repeat)

    def _save(self) -> None:
        password = self._new.value
        self._new.set_error("" if password else _("The password must not be empty."))
        if not password:
            self.form.focus_on(self._new)
            return
        mismatch = password != self._repeat.value
        self._repeat.set_error(_("The passwords do not match.") if mismatch else "")
        if mismatch:
            self.form.focus_on(self._repeat)
            return

        def done(result, error):
            ok, reason = result if result else (False, str(error))
            if not ok:
                # The inputs keep what was typed, for another try.
                text = _("The password could not be changed.")
                self.app.fail(self.title(),
                              "%s\n%s" % (text, reason) if reason else text)
                return
            self.app.notify(self._changed())
            self.app.refresh_lockable()
            # Empty inputs again, and the focus back on the first of them
            # rather than on the button below two blank lines.
            self.reload()
            self.form.focus_on(self._new)

        self.app.run_task(_("Changing password"),
                          lambda _progress: self._apply(password), done)


class SystemPassword(_PasswordPage):
    """Password of the system user root."""

    key = "password"

    def label(self) -> str:
        return _("System password")

    def intro(self) -> str:
        return _("Password of the system user root. It protects this console "
                 "and is used for SSH logins.")

    def body(self) -> list:
        state = {"set": ("good", _("set")),
                 "locked": ("warn", _("disabled"))}.get(
                     util.password_state("root"), ("warn", _("not set")))
        return [widgets.Card([widgets.info(_("Status"), state),
                              urwid.Divider()] + self._form_rows())]

    def _apply(self, password: str) -> Tuple[bool, str]:
        return util.reset_system_passwd(password), ""

    def _changed(self) -> str:
        return _("System password changed.")


class AdminPassword(_PasswordPage):
    """Password of the administration web interface."""

    key = "adminpw"

    def label(self) -> str:
        return _("Admin password")

    def intro(self) -> str:
        return _("Password of the administrator account of the administration "
                 "web interface.")

    def body(self) -> list:
        if not util.check_if_gradmin_exists():
            return [widgets.Card([widgets.line(
                ("warn", _("grommunio-admin is not installed.")))])]
        return [widgets.Card(self._form_rows())]

    def _apply(self, password: str) -> Tuple[bool, str]:
        ok, reason = util.reset_aapi_passwd(password)
        if not ok and "--password-stdin" in reason:
            # An admin-api from before it could be handed the password on
            # stdin. Say what helps instead of what argparse said.
            reason = _('grommunio-admin on this system is too old for this. '
                       'Update the system under "%s" and try again.') \
                % _("Repository & updates")
        return ok, reason

    def _changed(self) -> str:
        return _("Admin password changed.")
