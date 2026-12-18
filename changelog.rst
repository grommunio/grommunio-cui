2.x (current stable)
====================

* Choosing the "supported" repository also stores the credentials in
  ``/etc/grommunio-admin-common/license/credentials.txt``, where
  grommunio-admin and grommunio-repo read them.

2.0 (2026-12-16)
================

* Web console: the CUI in a browser over HTTPS on port 18443 (service
  ``grommunio-cui-web``, off by default). It asks for root's password, or for
  a one-time password while root has none (``grommunio-cui --web-otp``).
* Only root can unlock the console or, where root's password is locked, the
  members of wheel, sudo and admin. Before, any system account could.
* The console locks itself when root gets a password while it is open.
* Ctrl-C no longer makes the CUI kill a command it runs. While "Update the
  system" refreshes the repositories, it cancels the update.
* Keys and clicks no longer reach the UI while the terminal is too small to
  show it.
* Keys typed ahead of a command (update, terminal, setup wizard) are dropped.
* The ``grommunio-cui`` command passes its arguments on (``--help``, ``-v``).
* Fixed a crash when text pasted into a list picker matches nothing.
* The UI follows a resize of the terminal while a dialog is open or a command
  runs.
* The overview wraps long values instead of cutting them off.
* The logs page always shows the selected service.
* The mouse wheel no longer opens pages from the sidebar.
* Long notifications are shortened instead of blanking the footer.
* Confirmations of things that cannot be undone show what Enter does.
* Errors during the start of the CUI are written to the journal.
* A locked root password is shown as "disabled" rather than "set".
* The CUI starts without python3-pamela, though nobody can log in then.
* The repository page checks that there are packages for the system before it
  writes anything.
* The repository page no longer adds a second apt entry next to an existing
  ``grommunio.sources``, which apt refused.
* Translations are no longer loaded from the current directory.
* The overview shows the version of Debian and Ubuntu, not the code name.
* Redesigned user interface. A start page with the setup status, the next
  open step and the URLs of the administration web interface replaces the
  information screen; a sidebar replaces the main menu. Settings open next
  to the sidebar instead of in stacked dialogs, validation errors are shown
  at the input, and slow operations no longer freeze the screen.
* Colors follow the grommunio brand: the Linux console gets its color slots
  redefined while the CUI runs, terminals with 24-bit or 256 colors get the
  nearest match. A light color set is available with F1.
* Tab and Shift+Tab walk through all inputs and buttons of a form. Long
  lists (language, keyboard layout, time zone) are filtered by typing.
* The mouse works on the Linux console without gpm: the CUI reads mice and
  the pointing devices of virtual machines itself and draws the pointer.
* Warnings of Python libraries go to the journal instead of the screen.
* The logo is drawn at the resolution of the screen on the Linux console,
  with glyphs of its own in the console font for the time the CUI runs.
* The credentials of the "supported" repository are only asked for when that
  repository is selected, and the password is no longer displayed.
* On the console F10 logs out again. Started from a root shell the CUI no
  longer asks for the root password.
* Unexpected errors are written to the journal (``journalctl -t
  grommunio-cui``) and no longer end the CUI.
* If the admin password cannot be changed, the dialog says why: what
  grommunio-admin reported, or that the installed admin-api is too old for
  ``--password-stdin`` and the system needs an update.
* Cross-distribution support: openSUSE Leap 16.0, SLES 15, Debian 13,
  Ubuntu 24.04/26.04, RHEL 10. Distribution is detected at runtime from
  ``/etc/os-release`` and all operations dispatch to the right backend.
* New ``cui.distro`` module abstracts package manager, network backend,
  repository file layout and key import per family.
* yast2 dependency dropped on every distribution, openSUSE included.
* Built-in network configuration dialog reads the on-disk config of the
  active backend (``systemd-networkd`` ``.network``/``.netdev``,
  ``wicked`` ``ifcfg-`` files plus ``routes``/``config``,
  ``NetworkManager`` via ``nmcli``) and edits multiple IPv4/IPv6
  addresses, separate v4/v6 default gateways, static routes, DNS servers
  and bond devices (mode, MIIMON, members). Changes are written in the
  backend's native format and applied live.
* New language, keyboard layout, timezone and hostname dialogs backed by
  ``localectl``, ``timedatectl`` and ``hostnamectl``.
* ``zypper`` calls in "Update the system" and "Select software repositories"
  are routed through the platform's package manager.
* The ``install.sh`` helper now detects the package manager and installs the
  matching system packages.
* Security: the admin-API password is no longer passed to
  ``grommunio-admin passwd`` on the command line, where any local user could
  read it from ``/proc/<pid>/cmdline`` while the command ran. It is handed over
  on stdin via the new ``--password-stdin`` option instead. Requires an
  admin-api that supports that option; against an older one the reset fails
  visibly rather than falling back to the unsafe invocation.
* Bug fixes: invalid escape ``\\s`` regex, ``cffi.FFI.NULL`` (use ``bld.NULL``),
  tab/space mixing in ``get_last_login_time``, format-string-in-translation
  patterns that prevented gettext extraction.

1.1 (2025-02-06)
================

* Remove extraneous lineboxes from within a dialog
* Support Y2038-capable libwtmpdb interface for determining
  last login timestamp
