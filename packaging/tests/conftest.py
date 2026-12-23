"""Shared by the packaging levels: a private HOME with a recording systemctl, and certificates.

unit: the pure rules of privacy.py and the doctor; component: install.sh, uninstall.sh, the doctor's
checks and the privacy check against private folders, stubs and loopback sockets; integration: the
doctor and the privacy check as processes against the real couchloom-castd.
"""

import datetime as dt
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

import pytest

PACKAGING = Path(__file__).resolve().parents[1]
for folder in ("doctor", "checks", "flatpak", "update", "uxplay"):
    if str(PACKAGING / folder) not in sys.path:
        sys.path.insert(0, str(PACKAGING / folder))


def make_cert(path: Path, days: int, *, host: str | None = None, key_path: Path | None = None) -> None:
    """A self-signed certificate valid for ``days`` more days; ``host`` adds it as a DNS name."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host or "Living Room TV")])
    now = dt.datetime.now(dt.UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=days))
    )
    if host:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        builder = builder.add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    cert = builder.sign(key, hashes.SHA256())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    if key_path is not None:
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )


def stub(folder: Path, name: str, script: str) -> Path:
    """An executable ``name`` in ``folder`` running ``script`` with /bin/sh."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("#!/bin/sh\n" + script)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


class Home(type(Path())):
    """The private HOME, with ``log``: what the stub systemctl was asked."""

    log: Path


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A private HOME and XDG folders, and a recording systemctl first on PATH."""
    home = Home(tmp_path / "home")
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(name, raising=False)
    runtime = Path(tempfile.mkdtemp(prefix="clpk-", dir="/tmp"))  # socket paths stay short
    runtime.chmod(0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    # stop-receiver.sh looks for the receiver here, never among this machine's processes.
    (tmp_path / "proc").mkdir()
    monkeypatch.setenv("COUCHLOOM_CAST_PROC", str(tmp_path / "proc"))
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "systemctl.log"
    script = stubs / "systemctl"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{log}"\n'
        'case "$*" in "is-active firewalld.service" | "is-active nftables.service") '
        'echo "${STUB_FIREWALL:-inactive}"; exit 3 ;; '
        '*is-active*) echo "${STUB_ACTIVE:-inactive}"; exit 3 ;; '
        '*is-enabled*) echo "${STUB_ENABLED:-disabled}"; [ "${STUB_ENABLED:-}" = enabled ]; exit ;; esac\n'
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{stubs}:{os.environ['PATH']}")
    home.log = log
    yield home
    shutil.rmtree(runtime, ignore_errors=True)
