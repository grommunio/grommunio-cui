# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Start of the CUI in a web console session."""
import fcntl
import termios


def main() -> None:
    # dialog needs /dev/tty, and resizes a controlling terminal.
    try:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    except OSError:
        pass
    import cui  # pylint: disable=import-outside-toplevel
    cui.main_app()


if __name__ == "__main__":
    main()
