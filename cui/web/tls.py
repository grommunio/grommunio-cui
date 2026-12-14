# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 grommunio GmbH
"""Certificate of the web console: the appliance's, else a self-signed one."""
import datetime
import hashlib
import os
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from typing import List, Optional, Tuple

NGINX_CONF = "/etc/grommunio-common/nginx/ssl_certificate.conf"
APPLIANCE_PAIR = ("/etc/grommunio-common/ssl/server-bundle.pem",
                  "/etc/grommunio-common/ssl/server.key")
# Not in /etc/grommunio-common/ssl: grommunio-setup would take it for its own.
OWN_DIR = os.environ.get("CUI_WEB_STATE_DIR", "/var/lib/grommunio-cui/web")
OWN_PAIR = (OWN_DIR + "/selfsigned.crt", OWN_DIR + "/selfsigned.key")
_RECHECK_SECONDS = 5
_RENEW_SECONDS = 30 * 86400
_PEM = re.compile(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", re.S)


def configured_pair(conf: str = NGINX_CONF) -> Optional[Tuple[str, str]]:
    """The appliance's certificate and key (as nginx uses them), or None."""
    found = {}
    try:
        with open(conf, "r", encoding="utf-8") as handle:
            for line in handle:
                words = line.split("#", 1)[0].strip().rstrip(";").split()
                if len(words) == 2 and words[0] in ("ssl_certificate",
                                                    "ssl_certificate_key"):
                    found[words[0]] = words[1].strip("'\"")
    except OSError:
        pass
    pair = (found.get("ssl_certificate"), found.get("ssl_certificate_key"))
    for cert, key in (pair, APPLIANCE_PAIR):
        if cert and key and os.path.isfile(cert) and os.path.isfile(key):
            return cert, key
    return None


def _leaf_der(cert: str) -> bytes:
    with open(cert, "r", encoding="ascii", errors="replace") as handle:
        match = _PEM.search(handle.read())
    if match is None:
        raise ValueError("no certificate in %s" % cert)
    return ssl.PEM_cert_to_DER_cert(match.group(0))


def fingerprint(cert: str) -> str:
    """SHA-256 fingerprint of the first certificate, as browsers show it."""
    digest = hashlib.sha256(_leaf_der(cert)).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def _expires_soon(cert: str) -> bool:
    if shutil.which("openssl"):
        try:
            return subprocess.run(
                ["openssl", "x509", "-noout", "-checkend", str(_RENEW_SECONDS),
                 "-in", cert],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                check=False, timeout=15).returncode == 1
        except (OSError, subprocess.SubprocessError):
            return False
    try:
        # pylint: disable=import-outside-toplevel
        from cryptography import x509
        from cryptography.hazmat.backends import default_backend
        with open(cert, "rb") as handle:
            ends = x509.load_pem_x509_certificate(handle.read(), default_backend()).not_valid_after
    except (ImportError, OSError, ValueError):
        return False
    return (ends - datetime.datetime.utcnow()).total_seconds() < _RENEW_SECONDS


def _names() -> List[str]:
    """Host names for the certificate; no addresses, as they change with DHCP."""
    host = socket.gethostname() or "localhost"
    names = [host]
    try:
        fqdn = socket.getfqdn()
    except OSError:
        fqdn = ""
    if fqdn and fqdn != host and "." in fqdn and not fqdn.startswith("localhost"):
        names.append(fqdn)
    return names


def _with_openssl(names: List[str], cert: str, key: str) -> bool:
    """Create the pair with the openssl tool; False if it is missing."""
    if shutil.which("openssl") is None:
        return False
    command = [
        "openssl", "req", "-x509", "-nodes", "-days", "825",
        "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
        "-keyout", key, "-out", cert,
        "-subj", "/O=grommunio/CN=%s" % names[0][:64],
        "-addext", "subjectAltName=%s" % ",".join("DNS:%s" % name for name in names),
        "-addext", "basicConstraints=critical,CA:FALSE",
        "-addext", "extendedKeyUsage=serverAuth",
    ]
    result = subprocess.run(command, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, check=False, timeout=60)
    if result.returncode != 0:
        lines = result.stderr.decode(errors="replace").strip().splitlines()
        raise OSError("openssl failed: %s" % (lines[-1] if lines else result.returncode))
    return True


def _with_cryptography(names: List[str], cert: str, key: str) -> None:
    """For systems without the openssl tool (e.g. a minimal EL10)."""
    # pylint: disable=import-outside-toplevel
    from cryptography import x509
    from cryptography.hazmat.backends import default_backend
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    # Older versions of the module insist on the backend.
    backend = default_backend()
    private = ec.generate_private_key(ec.SECP256R1(), backend)
    subject = x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "grommunio"),
                         x509.NameAttribute(NameOID.COMMON_NAME, names[0][:64])])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject).issuer_name(subject)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=825))
        .add_extension(x509.SubjectAlternativeName(
            [x509.DNSName(name) for name in names]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
                       critical=False)
        .sign(private, hashes.SHA256(), backend))
    with open(key, "wb") as handle:
        handle.write(private.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()))
    with open(cert, "wb") as handle:
        handle.write(certificate.public_bytes(serialization.Encoding.PEM))


def make_self_signed(pair: Tuple[str, str] = OWN_PAIR) -> None:
    """Create a self-signed pair, valid 825 days: the most Apple devices accept."""
    cert, key = pair
    directory = os.path.dirname(cert)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    os.chmod(directory, 0o700)
    names = _names()
    with tempfile.TemporaryDirectory(dir=directory) as work:
        new_cert = os.path.join(work, "crt")
        new_key = os.path.join(work, "key")
        old_umask = os.umask(0o077)
        try:
            if not _with_openssl(names, new_cert, new_key):
                _with_cryptography(names, new_cert, new_key)
        finally:
            os.umask(old_umask)
        os.chmod(new_key, 0o600)
        os.chmod(new_cert, 0o644)
        os.replace(new_key, key)
        os.replace(new_cert, cert)


def _context(cert: str, key: str) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    try:
        context.minimum_version = ssl.TLSVersion.TLSv1_2
    except AttributeError:  # Python 3.6
        context.options |= ssl.OP_NO_TLSv1 | ssl.OP_NO_TLSv1_1
    context.options |= ssl.OP_NO_COMPRESSION | ssl.OP_CIPHER_SERVER_PREFERENCE
    context.load_cert_chain(cert, key)
    return context


def _stamp(paths) -> tuple:
    stamp = []
    for path in paths:
        try:
            info = os.stat(path)
            stamp.append((path, info.st_mtime_ns, info.st_size, info.st_ino))
        except OSError:
            stamp.append((path, None))
    return tuple(stamp)


class Certificates:
    """Provides the TLS context; notices when the certificate changes."""

    def __init__(self, log=None):
        self._log = log or (lambda message: None)
        self._lock = threading.Lock()
        self._context = None  # type: Optional[ssl.SSLContext]
        self._stamp = None
        self._checked = 0.0
        self.kind = ""  # "appliance" or "self-signed"
        self.path = ""
        self.fingerprint = ""

    def context(self) -> ssl.SSLContext:
        """The current context, rebuilt if the files have changed."""
        with self._lock:
            now = time.monotonic()
            if self._context is not None and now - self._checked < _RECHECK_SECONDS:
                return self._context
            self._checked = now
            pair = configured_pair()
            paths = pair or OWN_PAIR
            stamp = (pair is not None, _stamp(paths))
            if self._context is not None and stamp == self._stamp:
                return self._context
            self._load(pair)
            self._stamp = (pair is not None, _stamp(pair or OWN_PAIR))
            return self._context

    def _load(self, pair) -> None:
        if pair is not None:
            try:
                self._use("appliance", *pair)
                return
            except (OSError, ssl.SSLError, ValueError) as exc:
                self._log("Cannot use the certificate %s: %s" % (pair[0], exc))
        cert, key = OWN_PAIR
        usable = os.path.isfile(cert) and os.path.isfile(key) \
            and not _expires_soon(cert)
        if usable:
            try:
                self._use("self-signed", cert, key)
                return
            except (OSError, ssl.SSLError, ValueError) as exc:
                self._log("Cannot use the certificate %s: %s" % (cert, exc))
        make_self_signed()
        self._log("Created a self-signed certificate in %s" % cert)
        self._use("self-signed", cert, key)

    def _use(self, kind: str, cert: str, key: str) -> None:
        context = _context(cert, key)
        self._context = context
        self.kind = kind
        self.path = cert
        self.fingerprint = fingerprint(cert)
