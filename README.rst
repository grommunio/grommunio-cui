grommunio CUI
=============

grommunio CUI (console user interface) is a textgraphical interface for
managing the basic grommunio Appliance configuration.
It is localized, with selectable keyboard layouts and languages.

|shield-agpl|_ |shield-release|_ |shield-loc|

.. |shield-agpl| image:: https://img.shields.io/badge/license-AGPL--3.0-green
.. _shield-agpl: LICENSE.txt
.. |shield-release| image:: https://shields.io/github/v/tag/grommunio/grommunio-cui
.. _shield-release: https://github.com/grommunio/grommunio-cui/tags
.. |shield-loc| image:: https://img.shields.io/github/languages/code-size/grommunio/grommunio-cui

Supported platforms
===================

grommunio-cui targets server appliances and has been verified on:

* openSUSE Leap 16.0
* Debian 13
* Ubuntu 24.04 LTS and 26.04 LTS
* RHEL 10 (and rebuilds: Rocky, AlmaLinux, Oracle Linux)

Distribution detection is done at runtime via ``/etc/os-release``. Operations
that touch the host (package install, network config, locale, timezone) are
dispatched to the right backend automatically:

* **Package manager**: ``zypper`` (SUSE), ``dnf``/``yum`` (RHEL/Fedora),
  ``apt-get`` (Debian/Ubuntu). The *Repository & updates* page picks the
  right tool.
* **Network configuration**: ``systemd-networkd`` (openSUSE 16.0,
  Debian/Ubuntu Server, RHEL when configured that way), ``NetworkManager``
  (RHEL/Fedora default), ``wicked`` (SLES 15). The CUI
  auto-detects the active backend, reads the existing config, lets you edit
  IPv4/IPv6 addresses, default gateway and static routes, DNS, and (for
  systemd-networkd / wicked) bond devices, then writes the result back in
  the backend's native format and applies it live.
* **Language / Timezone / Keymap**: ``localectl`` and ``timedatectl``
  (systemd-native, works on all supported distros).

grommunio-cui does not depend on yast2 on any distribution.

User interface
==============

The start page shows the setup status of the appliance, the next open step
and the URLs of the administration web interface. A sidebar leads to the
settings; they open next to it instead of in stacked dialogs.

* **Up/Down** select a page, **Enter** opens it, **Esc** goes back.
* **Tab** and **Shift+Tab** walk through the inputs of a form.
* Long lists (language, keyboard layout, time zone) are narrowed down by
  typing.
* **F1** switches between the dark and the light color set, **F5** changes
  the keyboard layout, **F10** logs out on the console or exits when the CUI
  was started from a shell.
* The mouse works as well: a click on an entry, a button, a row or a check
  box, the wheel to scroll. In a terminal window the terminal reports the
  mouse. On the Linux console the CUI reads the pointing devices itself, so
  gpm is not needed; the pointer disappears as soon as a key is pressed.

The terminal has to be at least 80x24. Smaller sizes than 110x34 get a
narrower sidebar and tighter spacing.

On the system console the CUI asks for a password before it shows or changes
settings, unless root has none. It takes root's password or, where that is
locked (sudo systems), the one of a member of wheel, sudo or admin. The
console locks itself when root gets a password while it is open. The overview
and the logs can be read without logging in.

Colors follow the grommunio brand. The Linux console gets its sixteen color
slots redefined for the time the CUI runs; terminals with 24-bit or 256
colors get the nearest match. ``CUI_COLORS=vt|true|256|basic|mono`` overrides
the detection.

On the Linux console the logo is drawn at the resolution of the screen. For
that the CUI replaces up to fifty glyphs of the console font that a console
showing the CUI does not need (card suits, faces, frames of double lines) on
its own virtual console, and puts the original ones back when it ends or
opens the terminal. The shapes are those of the official logo. A character
cell has two colors only, so the logo is drawn in one color and its grey
shards as a fine chequerboard, which reads as a darker tone. Nothing has to
be installed or configured for this. It
takes a font with cells of 8x14, 8x16 or 16x32 pixels and a console of at
least 37 lines; with fewer lines or fewer glyphs to spare the logo comes out
smaller. Everywhere else the name stands without the logo: a terminal window
draws ready-made characters only, and those are too coarse for it.

Errors the CUI did not expect are written to the journal:
``journalctl -t grommunio-cui``.

Web console
===========

The CUI can also be used in a web browser, at ``https://<server>:18443/``.
This is off by default. Switch it on under *Tools, Web console*, where the
port can also be opened in firewalld or ufw, or with
``systemctl enable --now grommunio-cui-web.socket grommunio-cui-web.service``.

Log in with root's password. While root has no usable one, a one-time password
is needed instead: choose *Show one-time password* on the start page of the
console or run ``grommunio-cui --web-otp`` as root. It works once and for 15
minutes. Failed attempts are slowed down, and all logins go to the authpriv
log.

There is one session, which a new login takes over. It keeps running when the
browser goes away or the service restarts. A login ends after 30 minutes
without a browser or without activity, and after 12 hours. Running commands,
such as an update, are left to finish, and the next login finds them. They can
be ended under *Tools, Web console* on the console.

The certificate is the one from grommunio-setup, or a self-signed one in
``/var/lib/grommunio-cui/web`` until there is one. *Tools, Web console* shows
its SHA-256 fingerprint. A new certificate is picked up without a restart.

Ctrl-C in the browser copies a selection, or else goes to the console.
Ctrl-Shift-C and Ctrl-Shift-V copy and paste.

Getting Started
===============

Prerequisites
-------------

For CUI to work properly, the Python modules from `<requirements.txt>`_ need to
be present. The ``install.sh`` script installs them from the system package
manager when possible, falling back to ``pip`` otherwise.

Installation
------------

Make sure the path is correctly set:

.. code-block:: sh

	export PYTHONPATH="$PYTHONPATH:<cui_source_dir>"

or let the install script set up the dependencies and copy a wrapper script
to ``/usr/local/bin``:

.. code-block:: sh

	sudo ./install.sh

Support
=======

Support is available through grommunio GmbH and its partners. See
https://grommunio.com/ for details. A community forum is at
`<https://community.grommunio.com/>`_.

For direct contact and supplying information about a security-related
responsible disclosure, contact `security@grommunio.com <mailto:security@grommunio.com>`_.

Contributing
============

* https://docs.github.com/en/get-started/quickstart/contributing-to-projects
* Alternatively, upload commits to a git store of your choosing, or export the
  series as a patchset using `git format-patch
  <https://git-scm.com/docs/git-format-patch>`_, then convey the git
  link/patches through our direct contact address (above).

Translations
============

First, use xgettext from the package ``gettext-tools`` and run it to search for
``_`` function calls to generate the template .pot file via:

.. code-block:: sh

	xgettext -L Python --from-code=UTF-8 -k_ --package-name=grommunio-cui \
		--package-version=2.0 --copyright-holder="grommunio GmbH" \
		--msgid-bugs-address=dev@grommunio.com -o locale/cui.pot \
		$(find cui -name '*.py' | sort)

Then use ``msgmerge`` to merge the new or changed keys into the corresponding
language file.

.. code-block:: sh

	for lang in $(cd locale && echo */); do \
		msgmerge --update --no-fuzzy-matching \
			locale/$lang/LC_MESSAGES/cui.po locale/cui.pot; \
	done

The translations are managed through a `Weblate project
<https://hosted.weblate.org/projects/grommunio/grommunio-cui/>`_. Contributions
are regularly monitored and integrated in the release cycles of grommunio CUI.
