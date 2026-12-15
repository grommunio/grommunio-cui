# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""The web console: this console in a browser, on port 18443."""
import time
from typing import Optional

import urwid

from cui import util, webconsole
from cui.ui import theme, widgets
from cui.ui.pages import base

_ = util.init_localization()


class Web(base.Page):
    """Switch the web console on and off; how to log in to it."""

    key = "web"
    adaptive = True

    def __init__(self, app):
        super().__init__(app)
        # Answers of systemctl and the firewall; slow, so asked in the background.
        self._system = None
        self._shown = None

    def label(self) -> str:
        return _("Web console")

    def intro(self) -> str:
        return _("This console in a web browser, over an encrypted connection.")

    def leave(self) -> None:
        self._system = None

    def widget(self) -> urwid.Widget:
        if self._system is None:
            self._ask_system()
        return super().widget()

    def _ask_system(self) -> None:
        def ask():
            running = webconsole.state()
            port = running.port if running is not None else webconsole.PORT
            return {"installed": webconsole.installed(),
                    "enabled": webconsole.enabled(),
                    "firewall": webconsole.firewall(port)}

        def done(result, _error):
            if self.app.page is self:
                self._system = result or {"installed": False, "enabled": False,
                                          "firewall": ("", None)}
                self.reload()

        self.app.background(ask, done)

    def body(self) -> list:
        running = webconsole.state()
        self._shown = self._key(running)
        if self._system is None:
            return [widgets.Card([widgets.line(("muted", _("One moment, please ...")))])]
        if running is None and not self._system["installed"]:
            return [widgets.Card([widgets.line(_(
                "The web console is not installed on this system."))])]
        if running is None:
            return [self._off_card()]
        return [self._access_card(running), self._login_card(running)]

    def _off_card(self) -> widgets.Card:
        dot = theme.glyph("dot")
        rows = [widgets.info(_("State"), [("muted", dot + " "), _("off")]),
                urwid.Divider(),
                widgets.line(("muted", _(
                    "Once switched on, the web console starts with the system "
                    "and listens on port %d.") % webconsole.PORT))]
        if self._system["enabled"]:
            rows.append(widgets.line(("bad", _(
                "It is switched on but does not run; see Logs, "
                "grommunio-cui-web."))))
        if not self.app.web:
            rows += [urwid.Divider(), widgets.buttons(
                widgets.Button(_("Switch on"), lambda: self._switch(True), "primary"))]
        return widgets.Card(rows, _("Web console"))

    def _access_card(self, running) -> widgets.Card:
        dot = theme.glyph("dot")
        urls = webconsole.urls(running.port)
        span = widgets.label_span()
        rows = [widgets.info(_("State"), [("good", dot + " "), _("on")])]
        if widgets.compact():
            # Too long for the value column.
            rows.append(widgets.info(_("Address"), ""))
            rows += [widgets.line(("accent", url)) for url in urls[:4]]
        else:
            rows.append(widgets.info(_("Address"), ("accent", urls[0])))
            for url in urls[1:4]:
                rows.append(widgets.info("", ("accent", url), span))
        name, allowed = self._system["firewall"]
        if name and allowed is False:
            rows.append(widgets.info(_("Firewall"), ("bad", _(
                "%(firewall)s blocks port %(port)d.") % {
                    "firewall": name, "port": running.port})))
        if running.certificate == "self-signed":
            rows.append(widgets.info(_("Certificate"), _(
                "self-signed: the browser warns about it. Compare the "
                "fingerprint it shows with this one:")))
        else:
            rows.append(widgets.info(_("Certificate"), _(
                "the certificate of grommunio (from the setup). If the browser "
                "warns about it, compare the fingerprint it shows with this one:")))
        # Eight pairs fit into 80 columns.
        pairs = running.fingerprint.split(":")
        for start in range(0, len(pairs), 8):
            rows.append(widgets.line(("muted", ":".join(pairs[start:start + 8]))))
        if running.busy:
            rows += [urwid.Divider(), widgets.info(_("Session"), ("warn", _(
                "A command started in the web console still runs (an update, "
                "the setup wizard or a shell), or waits for Enter.")))]
        items = []
        if not self.app.web:
            if name and allowed is False:
                items.append(widgets.Button(
                    _("Open port"), lambda: self._open_port(running.port), "primary"))
            if running.busy:
                items.append(widgets.Button(_("End it"), self._end_session))
            items.append(widgets.Button(_("Switch off"), lambda: self._switch(False)))
        if items:
            rows += [urwid.Divider()] + widgets.button_rows(items, self.app.content_width())
        return widgets.Card(rows, _("Web console"))

    def _login_card(self, running) -> widgets.Card:
        rows = []
        if running.mode == "otp":
            rows.append(widgets.line(_(
                "root has no password yet, so the web console asks for a "
                "one-time password. Each one works once, for 15 minutes.")))
            rows.append(urwid.Divider())
            shown = self.app.otp.visible(running)
            if shown:
                rows.append(widgets.info(_("One-time password"), [
                    ("title", webconsole.show_otp(shown)), "  ",
                    ("muted", _("works once, until %s") % time.strftime(
                        "%H:%M", time.localtime(running.otp_expires)))]))
            else:
                rows.append(widgets.info(_("One-time password"), (
                    "muted", _("shown here when you ask for one"))))
        else:
            rows.append(widgets.line(_(
                "The web console asks for the password of root.")))
        rows.append(urwid.Divider())
        if running.login is None:
            rows.append(widgets.info(_("Logged in"), ("muted", _("nobody"))))
        else:
            address, since = running.login
            rows.append(widgets.info(_("Logged in"), _("from %(address)s since %(time)s") % {
                "address": address, "time": time.strftime("%H:%M", time.localtime(since))}))
        items = []
        if running.mode == "otp":
            items.append(widgets.Button(_("Show one-time password"), self._make_otp,
                                        "plain" if self.app.otp.visible(running) else "primary"))
        if running.login is not None and not self.app.web:
            items.append(widgets.Button(_("Log out web user"), self._end_login))
        if items:
            rows += [urwid.Divider()] + widgets.button_rows(items, self.app.content_width())
        return widgets.Card(rows, _("Login"))

    # --- actions -----------------------------------------------------------------

    def _switch(self, on: bool, confirmed: Optional[bool] = None) -> None:
        # confirmed: None asks first, True also ends a running command.
        if not on and confirmed is None:
            busy = webconsole.session_busy()
            if busy:
                text = _("A command started in the web console still runs (an "
                         "update, the setup wizard or a shell), or waits for "
                         "Enter. Switching off ends it.")
            else:
                text = _("The web console stops, and whoever is logged in to it "
                         "is logged out.")
            self.app.confirm(_("Switch off"), text, _("Switch off"),
                             lambda: self._switch(False, busy), danger=True)
            return
        confirmed = bool(confirmed)

        def done(ok, error):
            if not ok:
                if error is not None:
                    message = str(error)
                elif on:
                    message = _("The web console could not be switched on.")
                else:
                    message = _("The web console could not be switched off.")
                self.app.fail(_("Web console"), message)
            self._system = None
            self.reload()

        def change(_progress):
            ok = webconsole.switch(on, force=confirmed)
            if ok and on:
                # The server needs a moment for its certificate.
                deadline = time.monotonic() + 15
                while webconsole.state() is None and time.monotonic() < deadline:
                    time.sleep(0.2)
            return ok

        self.app.run_task(_("One moment, please ..."), change, done)

    def _open_port(self, port: int) -> None:
        def done(ok, error):
            if not ok:
                self.app.fail(_("Firewall"), str(error) if error else _(
                    "The port could not be opened."))
            self._system = None
            self.reload()

        self.app.run_task(_("One moment, please ..."),
                          lambda _progress: webconsole.open_port(port), done)

    def _make_otp(self) -> None:
        if not self.app.otp.make():
            self.app.fail(_("Web console"), _("No one-time password could be made."))
        self.reload()

    def _end_session(self) -> None:
        def end():
            self.app.run_task(_("One moment, please ..."),
                              lambda _progress: webconsole.end_session(force=True),
                              lambda _result, _error: self.reload())

        self.app.confirm(_("End it"), _(
            "Ends the command started in the web console, as if its terminal "
            "were closed. An update ended this way may leave the system half "
            "updated."), _("End it"), end, danger=True)

    def _end_login(self) -> None:
        def end():
            if webconsole.end_login():
                self.app.notify(_("The web user has been logged out."))
            self.reload()

        self.app.confirm(_("Log out web user"), _(
            "The browser has to log in again. Programs started from the web "
            "console, such as an update, are left to finish."),
            _("Log out"), end)

    def _key(self, running) -> tuple:
        if running is None:
            return ()
        return running.key() + (self.app.otp.visible(running),)

    def tick(self) -> None:
        if self._system is None or self.app.has_modals():
            return
        if self._key(webconsole.state()) != self._shown:
            self.reload()
