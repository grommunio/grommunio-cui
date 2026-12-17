# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Language, keyboard layout, time zone and time servers."""
import time

import urwid

from cui import localetime, status, util
from cui.ui import dialogs, widgets
from cui.ui.pages import base

_ = util.init_localization()

_NTP_DEFAULT = " ".join("%d.opensuse.pool.ntp.org" % i for i in range(4))
_FALLBACK_DEFAULT = " ".join("%d.pool.ntp.org" % i for i in range(4))


class Region(base.Page):
    """Settings backed by localectl, timedatectl and the time service."""

    key = "region"

    def __init__(self, app):
        super().__init__(app)
        self._clock = None

    def label(self) -> str:
        return _("Time & language")

    def intro(self) -> str:
        return _("Language, keyboard layout, time zone and time servers.")

    def leave(self) -> None:
        self._clock = None

    def body(self) -> list:
        self._locale = localetime.get_current_locale()
        self._zone = localetime.get_current_timezone()
        self._clock = urwid.Text("", wrap="clip")
        self.tick()
        synced = status.time_synchronized()
        config = localetime.get_ntp_config()
        self._ntp = widgets.Field("NTP", config.get("NTP") or _NTP_DEFAULT)
        self._fallback = widgets.Field(
            "FallbackNTP", config.get("FallbackNTP") or _FALLBACK_DEFAULT)
        return [
            widgets.Card([
                widgets.setting(_("System language"), self._locale or "-",
                                self._pick_language),
                widgets.setting(_("Keyboard layout"), util.get_current_kbdlayout(),
                                lambda: self.app.pick_keymap(self.reload)),
            ], _("Language")),
            widgets.Card([
                widgets.setting(_("Timezone"), self._zone or "-",
                                self._pick_timezone),
                widgets.info(_("Current time"), self._clock),
                widgets.info(_("Time synchronization"),
                             ("good", _("synchronized")) if synced
                             else ("warn", _("not synchronized"))),
            ], _("Date and time")),
            widgets.Card([
                widgets.line(("muted", _(
                    "Insert the NTP servers separated by <SPACE> char."))),
                urwid.Divider(),
                self._ntp,
                self._fallback,
                widgets.buttons(
                    widgets.Button(_("Save"), self._save_ntp, "primary")),
            ], _("Time servers")),
        ]

    def tick(self) -> None:
        if self._clock is not None:
            self._clock.set_text(time.strftime("%Y-%m-%d %H:%M:%S %Z"))

    def _pick_language(self) -> None:
        locales = localetime.list_locales()
        if not locales:
            self.app.fail(_("Language configuration"), _(
                "Could not enumerate available locales (is localectl installed?)."))
            return

        def chosen(value):
            if value != self._locale:
                self.app.set_language(value)

        self.app.open_modal(dialogs.Picker(
            self.app, _("Select system language"), locales, self._locale, chosen))

    def _pick_timezone(self) -> None:
        zones = localetime.list_timezones()
        if not zones:
            self.app.fail(_("Timezone configuration"), _(
                "Could not enumerate timezones (is timedatectl installed?)."))
            return

        def chosen(value):
            if value == self._zone:
                return

            def done(ok, error):
                if error is not None or not ok:
                    self.app.fail(_("Timezone configuration"),
                                  _("Failed to set the system timezone."))
                else:
                    time.tzset()
                    self.app.notify(_("System timezone set to %s.") % value)
                self.reload()

            self.app.run_task(_("Setting timezone"),
                              lambda _progress: localetime.set_timezone(value), done)

        self.app.open_modal(dialogs.Picker(
            self.app, _("Select system timezone"), zones, self._zone, chosen))

    def _save_ntp(self) -> None:
        servers = " ".join(self._ntp.value.split())
        fallback = " ".join(self._fallback.value.split())
        self._ntp.set_error("" if servers else _("Enter at least one time server."))
        if not servers:
            return

        def done(ok, error):
            if error is not None or not ok:
                self.app.fail(_("Time servers"),
                              _("The time servers could not be saved."))
            else:
                self.app.notify(_("Time servers saved."))
            self.reload()

        self.app.run_task(
            _("Saving time servers"),
            lambda _progress: localetime.set_ntp_config(servers, fallback), done)
