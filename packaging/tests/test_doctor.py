"""couchloom-cast-doctor against a private HOME, a stub systemctl and local sockets."""

import datetime as dt
import json
import socket
import sys
from pathlib import Path

import pytest
from conftest import PACKAGING

sys.path.insert(0, str(PACKAGING / "doctor"))
import couchloom_cast_doctor as doctor


@pytest.fixture
def places(home):
    return doctor.Places.from_env()


def levels(findings):
    return [(f.level, f.what) for f in findings]


def test_a_stopped_receiver_is_a_failure_with_the_commands(home, monkeypatch):
    monkeypatch.setenv("STUB_ACTIVE", "failed")
    [stopped, not_enabled] = doctor.check_service()
    assert stopped.level == "fail" and "journalctl --user -u couchloom-castd.service" in stopped.advice
    assert not_enabled.level == "warn"
    monkeypatch.setenv("STUB_ACTIVE", "active")
    monkeypatch.setenv("STUB_ENABLED", "enabled")
    assert levels(doctor.check_service()) == [("ok", "The receiver (couchloom-castd) is running")]


def test_ports_and_the_private_socket(places):
    native = socket.socket()
    native.bind(("127.0.0.1", 0))
    native.listen()
    port = native.getsockname()[1]
    found = doctor.check_ports(places, port, 1)
    assert found[0].level == "ok" and found[-1].what == "The TV app's local socket is missing"
    places.runtime.mkdir(parents=True)
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(places.runtime / "ui.sock"))
    (places.runtime / "ui.sock").chmod(0o600)
    assert doctor.check_ports(places, port, 1)[-1].level == "ok"
    (places.runtime / "ui.sock").chmod(0o666)
    assert doctor.check_ports(places, port, 1)[-1].level == "fail"
    native.close()
    assert doctor.check_ports(places, port, 1)[0].level == "fail"
    places.config.mkdir(parents=True)
    (places.config / "settings.json").write_text(json.dumps({"browser.origin": "https://cast.home.example"}))
    assert "reverse proxy" in doctor.check_ports(places, port, 1)[1].advice
    sock.close()


def make_cert(path: Path, days: int) -> None:
    pytest.importorskip("cryptography")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Living Room TV")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=days))
        .sign(key, hashes.SHA256())
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


@pytest.mark.parametrize("days,level", [(400, "ok"), (10, "warn")])
def test_the_identity_certificate(places, days, level):
    assert doctor.check_identity(places)[0].level == "warn"  # not made yet
    make_cert(places.data / "identity.cert.pem", days)
    assert doctor.check_identity(places)[0].level == level
    later = dt.datetime.now(dt.UTC) + dt.timedelta(days=days + 2)
    assert doctor.check_identity(places, now=later)[0].level == "fail"


def test_browser_access_and_certificate_renewal(places, monkeypatch):
    assert doctor.check_browser(places, offline=False)[0].level == "ok"  # off
    places.config.mkdir(parents=True)
    (places.config / "settings.json").write_text(json.dumps({"browser.origin": "https://cast.home.example"}))
    assert doctor.check_browser(places, offline=True)[0].level == "ok"
    soon = dt.datetime.now(dt.UTC) + dt.timedelta(days=5)
    monkeypatch.setattr(doctor, "remote_cert", lambda host, port=443: soon)
    [finding] = doctor.check_browser(places, offline=False)
    assert finding.level == "warn" and "renewal" in finding.advice
    monkeypatch.setattr(doctor, "remote_cert", lambda host, port=443: None)
    assert doctor.check_browser(places, offline=False)[0].level == "fail"


def test_the_ui_module_is_a_warning_only(home):
    [finding] = doctor.check_ui_module({"HOME": str(home), "XDG_DATA_HOME": str(home / "data")})
    if finding.level == "warn":
        assert "bigscreen-suite doctor" in finding.advice
    qml = home / "data/bigscreen-suite/bigscreen-ui/lib/x86_64-linux-gnu/qml/org/kde/bigscreen/ui"
    qml.mkdir(parents=True)
    (qml / "qmldir").write_text("module org.kde.bigscreen.ui\n")
    assert doctor.check_ui_module({"HOME": str(home), "XDG_DATA_HOME": str(home / "data")})[0].level == "ok"


def test_the_command_line(home, capsys, monkeypatch):
    monkeypatch.setenv("STUB_ACTIVE", "failed")
    assert doctor.run(["--offline", "--native-port", "1", "--browser-port", "1"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("fail") and "→" in out
    assert doctor.run(["--offline", "--json", "--native-port", "1", "--browser-port", "1"]) == 1
    assert json.loads(capsys.readouterr().out)[0]["level"] == "fail"
