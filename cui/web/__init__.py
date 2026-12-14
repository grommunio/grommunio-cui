# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""The web console: the CUI in a browser."""
import os

PORT = 18443
UNIT = "grommunio-cui-web.service"
SOCKET_UNIT = "grommunio-cui-web.socket"
RUN_DIR = os.environ.get("CUI_WEB_RUN_DIR", "/run/grommunio-cui/web")
SERVER_FILE = os.path.join(RUN_DIR, "server.json")
OTP_FILE = os.path.join(RUN_DIR, "otp")
LOGIN_FILE = os.path.join(RUN_DIR, "login.json")
HOST_DIR = os.path.join(RUN_DIR, "host")
