# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Overview: setup status, access URLs and system facts."""
import time

import urwid

from cui import status, util, webconsole
from cui.ui import theme, widgets
from cui.ui.pages import base

_ = util.init_localization()

_REFRESH_SECONDS = 5
_TONES = {status.OK: "good", status.TODO: "bad", status.HINT: "warn"}
# Columns the page needs to put the two large cards next to each other.
_WIDE = 100
# Rows the terminal needs for all three tiles when the cards are stacked.
_TALL = 36


def _tile(caption: str, value, note) -> widgets.Card:
    """Small card with a caption, one prominent value and a note."""
    # An address must stay readable in full, so value and note may wrap.
    rows = [widgets.line(("muted", util.upper(caption))),
            widgets.line([urwid.Text(value)])]
    if not widgets.compact():
        rows.append(urwid.Divider())
    rows.append(widgets.line([urwid.Text(note)]))
    return widgets.Card(rows, tight=True)


class Overview(base.Page):
    """Start page. Readable without logging in."""

    key = "overview"
    protected = False
    adaptive = True

    def __init__(self, app):
        super().__init__(app)
        self._checks = None
        self._shown = None
        self._memory = None
        self._load = None
        self._room = 0
        self._ticks = 0

    def label(self) -> str:
        return _("Overview")

    def intro(self) -> str:
        if self._checks is None:
            return ""
        if any(check.state == status.TODO for check in self._checks):
            return _("There are still some tasks missing to run/use grommunio.")
        return _("grommunio is set up on this system.")

    def widget(self) -> urwid.Widget:
        self._checks = status.collect()
        self._shown = self._state()
        return super().widget()

    def leave(self) -> None:
        self._memory = None

    def _state(self) -> tuple:
        """What the page shows, apart from the figures that never stand still."""
        return (tuple((check.key, check.state, check.detail)
                      for check in self._checks),
                tuple(status.addresses()), self._web())

    def _web(self):
        """(urls, one-time password or '', expiry) for the web console card, or None."""
        if self.app.locked or self.app.web or not self.app.is_root:
            return None
        running = webconsole.state()
        if running is None or running.mode != "otp":
            return None
        shown = self.app.otp.visible(running)
        # The host name may not be in the DNS yet.
        return (tuple(webconsole.urls(running.port)[:2]), shown,
                running.otp_expires if shown else 0)

    def _web_card(self, web, width: int) -> widgets.Card:
        urls, otp, expires = web
        span = max(widgets.text_width(_("Web console")),
                   widgets.text_width(_("One-time password")))
        room = width - 2 * widgets.GUTTER - span - 2
        if max(widgets.text_width(url) for url in urls) > room:
            # Too long for the value column.
            rows = [widgets.info(_("Web console"), "", span)]
            rows += [widgets.line(("accent", url)) for url in urls]
        else:
            rows = [widgets.info(_("Web console"), ("accent", urls[0]), span)]
            for url in urls[1:]:
                rows.append(widgets.info("", ("accent", url), span))
        if otp:
            rows.append(widgets.info(_("One-time password"), [
                ("title", webconsole.show_otp(otp)), "  ",
                ("muted", _("works once, until %s") % time.strftime(
                    "%H:%M", time.localtime(expires)))], span))
        else:
            rows.append(urwid.Divider())
            rows.append(widgets.buttons(widgets.Button(
                _("Show one-time password"), self._make_otp)))
        return widgets.Card(rows, tight=True)

    def _make_otp(self) -> None:
        if not self.app.otp.make():
            self.app.fail(_("Web console"), _(
                "No one-time password could be made."))
        self._shown = None
        self.reload()

    def _steps(self) -> dict:
        """Check key -> (page that resolves it, label of the button)."""
        return {
            "password": ("password", _("Set system password")),
            "network": ("network", _("Configure network")),
            "hostname": ("hostname", _("Set hostname")),
            "setup": ("setup", _("Run setup wizard")),
        }

    def body(self) -> list:
        self._ticks = 0
        width = self.app.content_width()
        wide = width >= _WIDE
        state, address, admin = self._tiles()
        setup = self._setup_card((width - 2) // 2 if wide else width)
        system = self._system_card((width - 2) // 2 if wide else width)
        web = self._shown[2]
        if wide:
            rows = [widgets.card_row([state, address, admin], width, [4, 4, 7]),
                    widgets.card_row([setup, system], width)]
            if web is not None:
                rows.insert(1, self._web_card(web, width))
            return rows
        # Where to reach the web interface is what an operator looks up
        # here; on a short terminal the other two tiles make way, as the
        # setup card says the same.
        rows = [admin, setup, system]
        if web is not None:
            rows.insert(1, self._web_card(web, width))
        if self.app.size()[1] >= _TALL:
            rows.insert(0, widgets.card_row([state, address], width))
        return rows

    def _tiles(self) -> list:
        dot = theme.glyph("dot")
        states = {check.key: check.state for check in self._checks}
        passed = sum(1 for value in states.values() if value == status.OK)
        if passed == len(states):
            value = [("good", dot + " "), ("title", _("Ready"))]
        elif status.TODO in states.values():
            value = [("bad", dot + " "), ("title", _("Action needed"))]
        else:
            value = [("warn", dot + " "), ("title", _("Warning"))]
        state = _tile(_("Status"), value, (
            "muted", _("%(passed)d of %(all)d checks passed") % {
                "passed": passed, "all": len(states)}))

        found = status.addresses()
        address = _tile(
            _("Address"),
            ("title", found[0][0]) if found else ("warn", _("no address")),
            ("muted", found[0][1] if found else ""))

        urls = status.access_urls()
        note = ("muted", _("Web interface"))
        if states.get("setup") != status.OK:
            value = ("muted", _("after setup"))
        elif states.get("web") != status.OK:
            value = ("bad", _("nginx is not running."))
        else:
            value = ("accent", urls[0][0])
            if len(urls) > 1:
                note = ("muted", urls[1][0])
        return [state, address, _tile(_("Administration"), value, note)]

    def _setup_card(self, width: int) -> widgets.Card:
        dot = theme.glyph("dot")
        # Leave 15 columns for an IPv4 address.
        room = width - 2 * widgets.GUTTER - 1 - 4
        span = max(6, min(max(widgets.text_width(check.label) for check in self._checks),
                          room - 15))
        rows = []
        for check in self._checks:
            tone = _TONES[check.state]
            # Not clipped: a cut address looks like another valid one.
            detail = urwid.Text(
                ("muted" if check.state == status.OK else tone, check.detail),
                align="right", wrap="space")
            rows.append(widgets.line([(1, (tone, dot)),
                                      (span, urwid.Text(check.label, wrap="space")),
                                      detail]))
        step = status.next_step(self._checks)
        if step is not None:
            target, label = self._steps()[step]
            rows += [urwid.Divider(), widgets.buttons(widgets.Button(
                label, lambda: self.app.goto(target), "primary"))]
        return widgets.Card(rows, _("Setup"))

    def _system_card(self, width: int) -> widgets.Card:
        facts = status.static_facts()
        self._memory = urwid.Text("", wrap="clip")
        self._load = urwid.Text("", wrap="clip")
        lines = (
            (_("Version"), facts["os"]),
            (_("Kernel"), facts["kernel"]),
            (_("Processor"), facts["cpu"]),
            (_("Memory"), self._memory),
            (_("Load"), self._load),
            (_("Running since"), facts["boot"]),
            (_("Last login"), facts["login"] or _("Unknown")),
        )
        span = max(widgets.text_width(name) for name, _value in lines)
        # Columns the values have; the memory bar adapts to them.
        self._room = width - 2 * widgets.GUTTER - span - 2
        self._measure()
        return widgets.Card(
            [widgets.info(name, value, span) for name, value in lines],
            _("System"))

    def _measure(self) -> None:
        """Refresh the figures that never stand still."""
        used, total = status.memory()
        amount = _("%(used)s of %(total)s") % {
            "used": util.get_hr(used), "total": util.get_hr(total)}
        bar = min(14, self._room - widgets.text_width(amount) - 2)
        self._memory.set_text(
            (widgets.meter(used / float(total or 1), bar) + ["  "]
             if bar >= 4 else []) + [amount])
        self._load.set_text("%.2f  %.2f  %.2f" % util.get_load())

    def tick(self) -> None:
        if self._memory is None:
            return
        self._ticks += 1
        if self._ticks % _REFRESH_SECONDS:
            return
        self._checks = status.collect()
        if self._state() != self._shown:
            # Rare enough to simply build the page anew.
            self.reload()
        else:
            self._measure()
