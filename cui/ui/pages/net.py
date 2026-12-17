# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Network page: interface list, interface editor and bond creation."""
import re
from typing import List

import urwid

from cui import network, util
from cui.ui import theme, widgets
from cui.ui.pages import base

_ = util.init_localization()


def _fit(least: int, most: int, *words: str) -> int:
    """Width of a table column for words, within least and most."""
    return max(least, min(most, max(widgets.text_width(word) for word in words)))


def _lines(text: str) -> List[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


class Network(base.Page):
    """Shows the interfaces; one of them can be opened for editing."""

    key = "network"

    def __init__(self, app):
        super().__init__(app)
        self._iface = ""  # interface open in the editor
        self._bond = False  # bond creation form is open

    def label(self) -> str:
        return _("Network")

    def title(self) -> str:
        path = [_("Network")]
        if self._bond:
            path.append(_("Create bond device"))
        elif self._iface:
            path.append(self._iface)
        return (" %s " % theme.glyph("more")).join(path)

    def intro(self) -> str:
        if self._bond:
            return _("Create a new bond device. Pick the mode, the MIIMON "
                     "interval and at least one physical member.")
        if self._iface:
            return _("One value per line. CIDR for addresses; "
                     "'<dest> via <gw>' for routes.")
        return _("Interfaces, addresses, routes and name servers.")

    def body(self) -> list:
        if self._bond:
            return self._bond_rows()
        if self._iface:
            return self._editor_rows()
        return self._list_rows()

    def leave(self) -> None:
        self._iface = ""
        self._bond = False

    def escape(self) -> bool:
        if not (self._iface or self._bond):
            return False
        self._back()
        return True

    def _back(self) -> None:
        self._iface = ""
        self._bond = False
        self.app.show_page(self, focus=True)

    def _open(self, iface: str) -> None:
        self._iface = iface
        self.app.show_page(self, focus=True)

    def _open_bond(self) -> None:
        self._bond = True
        self.app.show_page(self, focus=True)

    # --- interface list -----------------------------------------------------

    @staticmethod
    def _mode(iface: str) -> str:
        try:
            cfg = network.load_interface_config(iface)
        except Exception:  # pylint: disable=broad-except
            return "-"
        if cfg.bond_master:
            return cfg.bond_master
        if cfg.dhcp4 and cfg.dhcp6:
            return "DHCP"
        if cfg.dhcp4:
            return "DHCPv4"
        if cfg.dhcp6:
            return "DHCPv6"
        return _("static") if cfg.addresses else "-"

    def _columns(self, name, kind, link, addresses, mode) -> list:
        """Cells of one line of the interface table.

        The addresses are what matters; type and mode make way for them
        when the terminal is narrow.
        """
        room = self.app.content_width() - 2 * widgets.GUTTER
        states = (_("State"), _("up"), _("down"))
        if room < 58:
            return [(_fit(12, 14, _("Interface")), name), (_fit(6, 10, *states), link),
                    addresses]
        cells = [(_fit(14, 16, _("Interface")), name)]
        if room >= 70:
            cells.append((_fit(10, 12, _("Type")), kind))
        return cells + [(_fit(8, 12, *states), link), addresses,
                        (_fit(10, 12, _("Mode"), _("static")), mode)]

    def _list_rows(self) -> list:
        rows = []
        names = network.list_interfaces()
        if names:
            rows.append(widgets.line(self._columns(
                ("muted", _("Interface")), ("muted", _("Type")),
                ("muted", _("State")), ("muted", _("Addresses")),
                ("muted", _("Mode")))))
        else:
            rows.append(widgets.line(("muted", _("No network interfaces found."))))
        for name in names:
            state = network.current_runtime_state(name)
            addresses = ", ".join(state.get("addresses_v4") or [_("no IPv4")])
            link = ("good", _("up")) if state.get("is_up") else ("muted", _("down"))
            rows.append(widgets.Row(
                self._columns(name, str(state.get("kind", "ethernet")), link,
                              addresses, self._mode(name)),
                lambda name=name: self._open(name)))
        rows += [
            urwid.Divider(),
            widgets.buttons(widgets.Button(_("Create bond device"), self._open_bond)),
        ]
        gateways = network.current_default_gateways()
        return [
            widgets.Card(rows, _("Interfaces")),
            widgets.Card([
                widgets.info(_("Default gateway"), ", ".join(
                    gw for gw in (gateways.get("v4"), gateways.get("v6")) if gw) or "-"),
                widgets.info(_("DNS servers"),
                             ", ".join(network.current_dns_servers()) or "-"),
                widgets.info(_("Backend"), network.get_backend()),
            ], _("Routes and name servers")),
        ]

    # --- interface editor ---------------------------------------------------

    def _editor_rows(self) -> list:
        iface = self._iface
        cfg = network.load_interface_config(iface)
        state = network.current_runtime_state(iface)
        device = [cfg.kind, _("up") if state.get("is_up") else _("down")]
        if state.get("mac"):
            device.append(str(state["mac"]))
        self._dhcp4 = widgets.Check("IPv4", cfg.dhcp4)
        self._dhcp6 = widgets.Check("IPv6", cfg.dhcp6)
        self._addresses = widgets.Field(
            _("Addresses"), "\n".join(cfg.addresses), multiline=True)
        self._gateway4 = widgets.Field(_("Gateway IPv4"), cfg.gateway4)
        self._gateway6 = widgets.Field(_("Gateway IPv6"), cfg.gateway6)
        self._routes = widgets.Field(
            _("Static routes"),
            "\n".join("%s via %s" % (dest, via) if via else dest
                      for dest, via in cfg.routes),
            multiline=True)
        self._dns = widgets.Field(_("DNS servers"), "\n".join(cfg.dns), multiline=True)
        # The check boxes start where the text of the inputs below starts.
        automatic = urwid.Padding(widgets.TabColumns([
            (widgets.label_span() + 2, urwid.Text(("muted", "DHCP"))),
            (9, widgets.focusable(self._dhcp4)),
            (1, urwid.Text("")),
            (9, widgets.focusable(self._dhcp6)),
        ]), left=widgets.GUTTER, right=widgets.GUTTER)
        rows = [
            widgets.info(_("Device"), (" %s " % theme.glyph("sep")).join(device)),
            urwid.Divider(),
            automatic,
            urwid.Divider(),
            self._addresses,
            self._gateway4,
            self._gateway6,
            self._routes,
            self._dns,
        ]
        if cfg.kind == "bond":
            rows += [widgets.line(("muted", _(
                "Bond mode: %(mode)s   MIIMON: %(miimon)d ms   "
                "Members: %(members)s") % {
                    "mode": cfg.bond_mode, "miimon": cfg.bond_miimon,
                    "members": ", ".join(cfg.bond_members) or _("(none)")})),
                     urwid.Divider()]
        rows.append(
            widgets.buttons(widgets.Button(_("Save"), self._save, "primary"),
                            widgets.Button(_("Cancel"), self._back)))
        return [widgets.Card(rows)]

    def _reject(self, field: widgets.Field, message: str) -> None:
        field.set_error(message)
        self.form.focus_on(field)

    def _save(self) -> None:
        iface = self._iface
        for field in (self._addresses, self._gateway4, self._gateway6,
                      self._routes, self._dns):
            field.set_error("")
        addresses = _lines(self._addresses.value)
        for address in addresses:
            problem = network.validate_cidr(address)
            if problem:
                self._reject(self._addresses, _("Invalid address '%(addr)s': %(err)s") % {
                    "addr": address, "err": problem})
                return
        gateways = []
        for label, field in ((_("Gateway IPv4"), self._gateway4),
                             (_("Gateway IPv6"), self._gateway6)):
            gateway = field.value.strip()
            problem = network.validate_ip(gateway) if gateway else None
            if problem:
                self._reject(field, _("Invalid %(label)s '%(gw)s': %(err)s") % {
                    "label": label, "gw": gateway, "err": problem})
                return
            gateways.append(gateway)
        routes = []
        for line in _lines(self._routes.value):
            problem = network.validate_route(line)
            if problem:
                self._reject(self._routes, _("Invalid route '%(line)s': %(err)s") % {
                    "line": line, "err": problem})
                return
            parsed = network.parse_route_line(line)
            if parsed:
                routes.append(parsed)
        servers = _lines(self._dns.value)
        for server in servers:
            problem = network.validate_ip(server)
            if problem:
                self._reject(self._dns, _("Invalid DNS server '%(d)s': %(err)s") % {
                    "d": server, "err": problem})
                return

        # Keep what this form does not show: the bond settings, the file the
        # configuration came from and directives we do not manage.
        existing = network.load_interface_config(iface)
        cfg = network.InterfaceConfig(
            name=iface,
            kind=existing.kind,
            dhcp4=self._dhcp4.state,
            dhcp6=self._dhcp6.state,
            addresses=addresses,
            gateway4=gateways[0],
            gateway6=gateways[1],
            dns=servers,
            routes=routes,
            bond_mode=existing.bond_mode,
            bond_miimon=existing.bond_miimon,
            bond_members=existing.bond_members,
            bond_master=existing.bond_master,
        )
        cfg.source_file = existing.source_file
        cfg.extra_network = existing.extra_network
        cfg.extra_lines = existing.extra_lines
        cfg.raw_routes = existing.raw_routes

        def done(ok, error):
            if error is not None or not ok:
                self.app.fail(_("Network configuration"),
                              _("Failed to write the interface configuration."))
                return
            self.app.notify(_("Interface %(iface)s saved.") % {"iface": iface})
            self._back()

        self.app.run_task(_("Applying network configuration"),
                          lambda _progress: network.save_interface_config(cfg), done)

    # --- bond creation ------------------------------------------------------

    def _bond_rows(self) -> list:
        candidates = network.list_bondable_interfaces()
        if not candidates:
            return [widgets.Card([
                widgets.line(("warn", _(
                    "No physical interfaces available for bonding."))),
                urwid.Divider(),
                widgets.buttons(widgets.Button(_("Cancel"), self._back)),
            ])]
        taken = {name for name in network.list_interfaces()
                 if name.startswith("bond")}
        suggested = next(("bond%d" % number for number in range(16)
                          if "bond%d" % number not in taken), "bond0")
        self._bond_name = widgets.Field(_("Bond name"), suggested)
        self._bond_miimon = widgets.Field(_("MIIMON (ms)"), "100")
        self._bond_modes = []
        self._bond_members = []
        rows = [self._bond_name, self._bond_miimon,
                widgets.line(("muted", _("Mode")))]
        for mode in network.BOND_MODES:
            rows.append(widgets.highlight(widgets.Radio(
                self._bond_modes, mode, mode == "active-backup")))
        rows += [urwid.Divider(), widgets.line(("muted", _("Members")))]
        for name in candidates:
            check = widgets.Check(name)
            self._bond_members.append((name, check))
            rows.append(widgets.highlight(check))
        rows += [
            urwid.Divider(),
            widgets.buttons(widgets.Button(_("Save"), self._create_bond, "primary"),
                            widgets.Button(_("Cancel"), self._back)),
        ]
        return [widgets.Card(rows)]

    def _create_bond(self) -> None:
        self._bond_name.set_error("")
        self._bond_miimon.set_error("")
        name = self._bond_name.value.strip()
        if not re.match(r"^bond[0-9]+$", name):
            self._reject(self._bond_name,
                         _("Bond name must look like 'bond0', 'bond1', ..."))
            return
        try:
            miimon = int(self._bond_miimon.value.strip() or "100")
        except ValueError:
            miimon = 0
        if miimon <= 0:
            self._reject(self._bond_miimon,
                         _("MIIMON must be a positive integer (milliseconds)."))
            return
        mode = next((radio.label for radio in self._bond_modes if radio.state),
                    "active-backup")
        members = [member for member, check in self._bond_members if check.state]
        if not members:
            self.app.fail(_("Bond creation"),
                          _("Select at least one physical member."))
            return
        cfg = network.InterfaceConfig(
            name=name, kind="bond", bond_mode=mode, bond_miimon=miimon,
            bond_members=members, dhcp4=True)

        def done(ok, error):
            if error is not None or not ok:
                self.app.fail(_("Bond creation"),
                              _("Failed to create the bond device."))
                return
            self.app.notify(_("Bond %(name)s created with %(count)d members.") % {
                "name": name, "count": len(members)})
            self._back()

        self.app.run_task(_("Applying network configuration"),
                          lambda _progress: network.create_bond(cfg), done)
