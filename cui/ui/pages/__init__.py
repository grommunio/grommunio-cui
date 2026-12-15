# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""The pages of the user interface and their order in the sidebar."""
from cui import util
from cui.ui.pages.hostname import Hostname
from cui.ui.pages.logs import Logs
from cui.ui.pages.net import Network
from cui.ui.pages.overview import Overview
from cui.ui.pages.passwords import AdminPassword, SystemPassword
from cui.ui.pages.region import Region
from cui.ui.pages.setup import Setup
from cui.ui.pages.software import Software
from cui.ui.pages.tools import Power, Terminal
from cui.ui.pages.web import Web

_ = util.init_localization()


def create(app) -> list:
    """Return the sidebar groups as [(label, [page, ...]), ...]."""
    return [
        (_("System"), [Overview(app), Network(app), Hostname(app),
                       Region(app), SystemPassword(app)]),
        ("grommunio", [Setup(app), AdminPassword(app), Software(app)]),
        (_("Tools"), [Logs(app), Terminal(app), Web(app), Power(app)]),
    ]
