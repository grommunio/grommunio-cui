# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Common base of the pages shown next to the sidebar."""
from typing import List, Optional

import urwid

from cui.ui import widgets


def frame(listbox: urwid.ListBox) -> urwid.Widget:
    """Give a page's row list its scroll mark."""
    return widgets.ScrollPane(listbox)


class Page:
    """One entry of the sidebar and what it shows in the content area.

    A page describes itself with label(), title() and intro() and returns its
    rows, usually cards, from body(). Pages are rebuilt from scratch whenever
    they are shown, so they always reflect the current state of the system.
    """

    key = ""
    # Pages that change the system are only shown after authentication.
    protected = True
    # Set by pages whose layout depends on the size of the terminal and that
    # hold no input, so they can be rebuilt whenever the size changes.
    adaptive = False

    def __init__(self, app):
        self.app = app
        self.form = None  # type: Optional[widgets.FormList]

    def label(self) -> str:
        """Name of the page in the sidebar."""
        raise NotImplementedError

    def title(self) -> str:
        return self.label()

    def intro(self) -> str:
        """One or two sentences below the title."""
        return ""

    def body(self) -> List[urwid.Widget]:
        """Rows below the heading."""
        return []

    def heading(self) -> List[urwid.Widget]:
        # The blank lines put the title level with the name in the sidebar.
        rows = [urwid.Divider(top=0 if widgets.compact() else 1),
                urwid.Text(("title", self.title()))]
        intro = self.intro()
        if intro:
            rows.append(urwid.Text(("muted", intro)))
        rows.append(urwid.Divider())
        return rows

    def widget(self) -> urwid.Widget:
        """Build the content area."""
        self.form = widgets.FormList(self.heading() + self.body())
        return frame(self.form)

    def has_inputs(self) -> bool:
        return self.form is not None and self.form.has_inputs()

    def reload(self) -> None:
        """Rebuild the page, keeping the focus where it was if possible."""
        path = widgets.focus_path(self.form) if self.form is not None else []
        self.app.show_page(self)
        if self.form is not None:
            widgets.restore_focus(self.form, path)

    def hints(self) -> list:
        """Key hints for the footer while the page has the focus."""
        return []

    def keypress(self, key: str) -> Optional[str]:
        """Handle a key no input of the page wanted. Return it if unused."""
        return key

    def escape(self) -> bool:
        """Step back inside the page. False if there is nothing to leave."""
        return False

    def leave(self) -> None:
        """Called when another page takes over."""

    def tick(self) -> None:
        """Called once per second while the page is on display."""
