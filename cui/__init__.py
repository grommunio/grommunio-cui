#!/usr/bin/python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2021-2026 grommunio GmbH
"""The main module of grommunio-cui."""
import sys
import syslog
import traceback
import warnings
from typing import Optional, Tuple

from cui import util

_ = util.init_localization()


def create_application() -> Tuple[Optional[object], bool]:
    """Creates and returns the main application"""
    if "--help" in sys.argv:
        print(_("Usage: %s [OPTIONS]") % sys.argv[0])
        print(_("\tOPTIONS:"))
        print(_("\t\t--help: Show this message."))
        print(_("\t\t-v/--debug: Verbose/Debugging mode."))
        from cui.web import PORT  # pylint: disable=import-outside-toplevel
        print(_("\t\t--web: Run the web console (port %d).") % PORT)
        return None, True
    # Imported late so that --help works without a terminal.
    from cui.ui.app import App  # pylint: disable=import-outside-toplevel
    return App(debug="-v" in sys.argv or "--debug" in sys.argv), True


def _log_warning(message, category, filename, lineno, _file=None, _line=None):
    """Send a warning to the journal; on the terminal it would be scribbled
    across the user interface."""
    syslog.syslog(syslog.LOG_WARNING, "%s:%s: %s: %s" % (
        filename, lineno, category.__name__, message))


def main_app():
    """Starts main application."""
    if "--web" in sys.argv:
        from cui.web import server  # pylint: disable=import-outside-toplevel
        sys.exit(server.main())
    syslog.openlog("grommunio-cui")
    warnings.showwarning = _log_warning
    try:
        application = create_application()[0]
        if application is None:
            return
        application.start()
    except BaseException as exc:
        # The restart of the service wipes the traceback off the console.
        if not isinstance(exc, (SystemExit, KeyboardInterrupt)):
            for line in traceback.format_exc().splitlines():
                syslog.syslog(syslog.LOG_ERR, line)
        raise
    print("\n\x1b[J")


if __name__ == "__main__":
    main_app()
