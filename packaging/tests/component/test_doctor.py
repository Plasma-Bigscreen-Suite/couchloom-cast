"""couchloom-cast-doctor against a private HOME, a stub systemctl and local sockets."""

import contextlib
import datetime as dt
import errno
import ipaddress
import json
import os
import socket
import ssl
import threading

import couchloom_cast_doctor as doctor
import pytest
from conftest import make_cert, stub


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


class FakeSocket:
    """``ui.sock`` that greets with a snapshot and answers each connection with fixed lines."""

    def __init__(self, places, *lines):
        places.runtime.mkdir(parents=True, exist_ok=True)
        self.path = places.runtime / "ui.sock"
        self.path.unlink(missing_ok=True)
        self.asked = []
        self.lines = [json.dumps(x).encode() if isinstance(x, dict) else x for x in lines]
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(str(self.path))
        self.listener.listen()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        client, _ = self.listener.accept()
        with client:
            client.sendall(b'{"type": "snapshot"}\n')
            self.asked.append(json.loads(client.makefile("rb").readline()))
            client.sendall(b"".join(line + b"\n" for line in self.lines))

    def close(self):
        self.thread.join(5)
        self.listener.close()


def outcome(ok, *steps):
    block = {"checking": False, "last": {"ok": ok, "steps": list(steps)}}
    return (
        {"id": 1, "ok": True, "result": {"checking": True}},
        {"type": "event", "event": "browser", "data": {"checking": True, "last": None}},
        {"type": "event", "event": "browser", "data": block},
    )


def test_the_browser_test_is_the_receivers_own(places):
    origin = "https://cast.home.example"
    places.config.mkdir(parents=True)
    (places.config / "settings.json").write_text(json.dumps({"browser.origin": origin}))
    receiver = FakeSocket(places, *outcome(True, {"id": "name", "state": "pass"}))
    [works] = doctor.check_browser(places, offline=False)
    receiver.close()
    assert receiver.asked == [{"id": 1, "command": "browser.test"}]
    assert works.level == "ok" and works.what.startswith(f"{origin} reaches this TV")

    receiver = FakeSocket(
        places,
        *outcome(
            False,
            {"id": "certificate", "state": "warn", "reason": "cert_expiring", "detail": "9"},
            {"id": "websocket", "state": "fail", "reason": "websocket_blocked", "detail": None},
            {"id": "page", "state": "fail", "reason": "something_new"},
        ),
    )
    found = doctor.check_browser(places, offline=False)
    receiver.close()
    assert levels(found) == [
        ("warn", f"{origin}: the certificate should have been renewed by now (9)"),
        ("fail", f"{origin}: WebSockets do not get through"),
        ("fail", f"{origin}: it does not work"),
    ]
    assert "Upgrade" in found[1].advice


def test_every_reason_of_the_test_has_words():
    from couchloom_protocol.constants import BROWSER_REASONS

    assert set(BROWSER_REASONS) - {"listener"} == set(doctor.BROWSER_PROBLEMS)  # check_ports has that one


def test_a_receiver_that_cannot_test_leaves_the_certificate(places, monkeypatch):
    places.config.mkdir(parents=True)
    (places.config / "settings.json").write_text(json.dumps({"browser.origin": "https://cast.home.example"}))
    monkeypatch.setattr(doctor, "remote_cert", lambda host, port=443: None)
    refused = {"id": 1, "ok": False, "error": {"code": "not_found"}}
    for answer in (refused, b"not json"):
        receiver = FakeSocket(places, answer)
        assert "valid certificate" in doctor.check_browser(places, offline=False)[0].what
        receiver.close()


def test_the_port_for_a_proxy_on_another_machine(places):
    places.config.mkdir(parents=True)
    (places.config / "settings.json").write_text(
        json.dumps({"browser.origin": "https://cast.home.example", "browser.proxy_address": "192.168.1.5"})
    )
    with socket.socket() as lan:
        lan.bind(("127.0.0.1", 0))
        lan.listen()
        port = lan.getsockname()[1]
        (places.config / "receiver.json").write_text(json.dumps({"browser_lan_port": port}))
        found = levels(doctor.check_ports(places, 1, 1))
        assert (
            "ok",
            f"Only the reverse proxy at 192.168.1.5 may connect from the network: port {port}",
        ) in found
    found = levels(doctor.check_ports(places, 1, 1))
    assert ("fail", f"Nothing listens on port {port} (the reverse proxy at 192.168.1.5)") in found


def test_printing_the_proxys_configuration(places, capsys):
    assert doctor.run(["--proxy-config", "caddy"]) == 1
    assert capsys.readouterr().err.startswith("Start the receiver")
    text = "cast.home.example {\n}\n"
    receiver = FakeSocket(places, {"id": 1, "ok": True, "result": {"proxy": "caddy", "text": text}})
    assert doctor.run(["--proxy-config", "caddy"]) == 0
    receiver.close()
    assert receiver.asked[0]["proxy"] == "caddy" and capsys.readouterr().out == text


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
    assert out.startswith("ok    Checking the per-user install\nfail") and "→" in out
    assert "warn  yt-dlp is not bundled: Twitch and Vimeo links open in the web browser instead" in out
    assert doctor.run(["--offline", "--json", "--native-port", "1", "--browser-port", "1"]) == 1
    assert [f["level"] for f in json.loads(capsys.readouterr().out)][:2] == ["ok", "fail"]


def test_without_systemd(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert doctor.systemctl("is-active", doctor.UNIT) == "unavailable"
    [finding] = doctor.check_service()
    assert (finding.level, finding.advice) == ("warn", "Start couchloom-castd yourself")


def test_a_systemctl_that_cannot_run_is_unavailable(tmp_path, monkeypatch):
    broken = tmp_path / "bin" / "systemctl"
    broken.parent.mkdir()
    broken.write_text("#!/nonexistent/interpreter\n")
    broken.chmod(0o755)
    monkeypatch.setenv("PATH", str(broken.parent))
    assert doctor.systemctl("is-active", doctor.UNIT) == "unavailable"


def test_a_silent_systemctl_is_unknown(home, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(stub(tmp_path / "quiet", "systemctl", "exit 0\n").parent))
    assert doctor.systemctl("is-active", doctor.UNIT) == "unknown"


def test_the_browser_upstream_listening(places):
    upstream = socket.socket()
    upstream.bind(("127.0.0.1", 0))
    upstream.listen()
    port = upstream.getsockname()[1]
    found = doctor.check_ports(places, 1, port)
    assert ("ok", f"The browser upstream listens on 127.0.0.1:{port}") in levels(found)
    upstream.close()


def test_ports_default_to_the_receiver_configuration(places):
    places.config.mkdir(parents=True)
    (places.config / "receiver.json").write_text(json.dumps({"native_port": 1, "browser_port": 2}))
    assert levels(doctor.check_ports(places, None, None))[0] == ("fail", "Nothing listens on port 1 (phones)")


def test_an_unreadable_certificate(places):
    places.data.mkdir(parents=True)
    (places.data / "identity.cert.pem").write_text("-----BEGIN CERTIFICATE-----\nnot base64\n")
    [finding] = doctor.check_identity(places)
    assert finding.level == "fail" and finding.what == "The TV's certificate cannot be read"


class TlsSite:
    """A loopback HTTPS endpoint for ``localhost`` that completes handshakes until closed."""

    def __init__(self, folder, days):
        self.cert, key = folder / "site.pem", folder / "site.key"
        make_cert(self.cert, days, host="localhost", key_path=key)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(self.cert, key)
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.port = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                raw, _ = self.listener.accept()
            except OSError:
                return
            try:
                with self.context.wrap_socket(raw, server_side=True):
                    pass
            except (OSError, ssl.SSLError):
                raw.close()

    def close(self):
        self.listener.close()
        self.thread.join(5)


@pytest.fixture
def site(tmp_path):
    made = []

    def start(days):
        made.append(TlsSite(tmp_path, days))
        return made[-1]

    yield start
    for one in made:
        one.close()


def test_the_browser_address_certificate_over_tls(places, site, monkeypatch):
    served = site(90)
    origin = f"https://localhost:{served.port}"
    places.config.mkdir(parents=True)
    (places.config / "settings.json").write_text(json.dumps({"browser.origin": origin}))
    # Not trusted by this machine: the same answer as a proxy that is down.
    assert doctor.remote_cert("localhost", served.port) is None
    [untrusted] = doctor.check_browser(places, offline=False)
    assert (
        untrusted.level == "fail" and untrusted.what == f"{origin} does not answer with a valid certificate"
    )
    # Trusted (as a public certificate would be): the days left are counted.
    monkeypatch.setenv("SSL_CERT_FILE", str(served.cert))
    expires = doctor.remote_cert("localhost", served.port)
    assert expires is not None and 88 <= doctor.days_left(expires) <= 90
    [valid] = doctor.check_browser(places, offline=False)
    assert valid.level == "ok" and valid.what.startswith("The certificate of localhost is valid for ")


def test_mpv(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    [missing] = doctor.check_players()
    assert missing.level == "warn" and missing.advice == "Install mpv"
    monkeypatch.setenv("PATH", str(stub(tmp_path / "players", "mpv", "exit 0\n").parent))
    assert levels(doctor.check_players()) == [("ok", "mpv is installed (direct videos, files and mirroring)")]


# -- the Flatpak ---------------------------------------------------------------------------------

APP_ID = "io.github.plasmabigscreensuite.CouchloomCast"


def fake_flatpak(folder, location):
    """A ``flatpak`` that knows the app installed at ``location`` (None: not installed)."""
    answer = f'echo "{location}"; exit 0' if location else 'echo "error: not installed" >&2; exit 1'
    return stub(folder, "flatpak", f'[ "$*" = "info --show-location {APP_ID}" ] || exit 9\n{answer}\n')


def test_the_flatpaks_location_comes_from_flatpak_info(tmp_path, monkeypatch):
    files = tmp_path / "installed"
    monkeypatch.setenv("PATH", str(fake_flatpak(tmp_path / "yes", files).parent))
    assert doctor.flatpak_location() == files
    monkeypatch.setenv("PATH", str(fake_flatpak(tmp_path / "no", None).parent))
    assert doctor.flatpak_location() is None
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert doctor.flatpak_location() is None  # no flatpak at all
    broken = stub(tmp_path / "broken", "flatpak", "")
    broken.write_text("#!/nonexistent/interpreter\n")
    monkeypatch.setenv("PATH", str(broken.parent))
    assert doctor.flatpak_location() is None


def test_a_receiver_left_from_before_an_update_is_found(tmp_path):
    proc, installed = tmp_path / "proc", tmp_path / "stable/bbb222"

    def process(pid, commit, comm="couchloom-castd", app=APP_ID):
        folder = proc / str(pid)
        (folder / "root").mkdir(parents=True)
        (folder / "comm").write_text(comm + "\n")
        if app:
            info = f"[Application]\nname={app}\n\n[Instance]\napp-commit={commit}\n"
            (folder / "root/.flatpak-info").write_text(info)

    def check(kind=doctor.FLATPAK, location=lambda: installed):
        return doctor.check_running_version(kind, location, proc)

    process(5, "bbb222", comm="bwrap")
    process(6, "bbb222", app="org.example.Other")
    process(7, "", app=None)  # outside a sandbox: the per-user install's
    assert check() == []  # no receiver: check_service says so
    process(20, "bbb222")
    assert levels(check()) == [("ok", "The running receiver is the installed version")]
    assert check(doctor.NATIVE) == [] and check(location=lambda: None) == []
    process(21, "bbb222")
    assert levels(check()) == [("fail", "More than one receiver is running (process 20 21)")]
    process(9, "aaa111")
    [stale] = check()
    assert stale.level == "fail"
    assert stale.what == "A receiver from before the last update is still running (process 9)"
    assert stale.advice == "kill 9; systemctl --user restart couchloom-castd.service"


def test_the_socket_answers_only_while_something_listens(tmp_path):
    sock = tmp_path / "ui.sock"
    assert not doctor.ui_answers(sock)
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(sock))
    server.listen()
    assert doctor.ui_answers(sock)
    server.close()


def test_the_command_line_finds_the_flatpak_by_itself(home, tmp_path, capsys, monkeypatch):
    files = tmp_path / "installed"
    (files / "files/bin").mkdir(parents=True)
    (files / "files/bin/mpv").write_text("")
    folder = fake_flatpak(tmp_path / "flatpak-bin", files).parent
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    monkeypatch.setenv("STUB_ACTIVE", "active")
    monkeypatch.setenv("STUB_ENABLED", "enabled")
    assert doctor.run(["--offline", "--json", "--native-port", "1", "--browser-port", "1"]) == 1
    findings = {f["what"]: f["level"] for f in json.loads(capsys.readouterr().out)}
    assert findings[f"Checking the Flatpak {APP_ID}"] == "ok"
    assert findings["mpv is in the Flatpak (direct videos, files and mirroring)"] == "ok"
    assert findings["The Flatpak has no KDE Bigscreen UI: the TV app shows only a message"] == "fail"
    assert "is-active couchloom-castd.service" in home.log.read_text()


def test_the_command_line_inside_the_flatpak(home, capsys, monkeypatch):
    monkeypatch.setenv("FLATPAK_ID", APP_ID)
    assert doctor.run(["--offline", "--install", "sandbox", "--native-port", "1", "--browser-port", "1"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("ok    Checking inside the Flatpak\nfail  The receiver is not running\n")
    assert not home.log.exists()  # systemd is not asked from inside


def test_updates_the_units_the_setting_and_the_last_run(places, monkeypatch):
    # nothing set up yet: the timer and the path unit are off and the updater never ran
    assert levels(doctor.check_updates(places=places)) == [
        ("warn", "Nightly updates are off (disabled)"),
        ("warn", "Update now on the TV will not start the updater"),
        ("warn", "The updater has not run on this TV"),
    ]
    monkeypatch.setenv("STUB_ENABLED", "enabled")
    (places.data / "update").mkdir(parents=True)
    state = places.data / "update/state.json"
    state.write_text(json.dumps({"version": "0.4.0", "last": {"outcome": "up_to_date"}}))
    assert levels(doctor.check_updates(places=places)) == [
        ("ok", "Nightly updates are on (couchloom-cast-update.timer)"),
        ("ok", "Version 0.4.0; last update check: up to date"),
    ]
    state.write_text(json.dumps({"last": {"outcome": "failed", "reason": "checksum", "detail": "bad file"}}))
    places.config.mkdir(parents=True)
    (places.config / "settings.json").write_text('{"update.auto": false}')
    [setting, failed] = doctor.check_updates(places=places)[1:]
    assert setting.what.startswith("Automatic updates are off in TV preferences")
    assert failed.level == "warn" and failed.what == "The last update failed: bad file"
    assert "journalctl --user -u couchloom-cast-update" in failed.advice
    # inside the Flatpak systemd is not asked; the state file still is
    state.write_text(json.dumps({"phase": "idle"}))
    assert levels(doctor.check_updates(doctor.SANDBOX, places)) == [
        ("ok", "Automatic updates are off in TV preferences; Update now still works"),
        ("ok", "Version ?; last update check: not checked yet"),
    ]


def speaking_socket(folder, line):
    """A ui.sock that greets with ``line``, like the receiver's snapshot."""
    folder.mkdir(parents=True, exist_ok=True)
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(folder / "ui.sock"))
    server.listen()

    def greet():
        with contextlib.suppress(OSError):
            while True:
                client, _ = server.accept()
                with client:
                    client.sendall(line)

    threading.Thread(target=greet, daemon=True).start()
    return server


@pytest.mark.parametrize(
    "airplay, level, words",
    [
        ({"available": False}, "ok", "not installed"),
        ({"available": True, "enabled": False}, "ok", "AirPlay is off"),
        ({"available": True, "enabled": True, "reachable": True}, "ok", "7100-7102"),
        (
            {"available": True, "enabled": True, "reachable": False, "reason": "no_mdns"},
            "warn",
            "avahi-daemon",
        ),
        ({"available": True, "enabled": True, "reachable": False, "reason": None}, "warn", "journalctl"),
    ],
)
def test_airplay_as_the_receiver_sees_it(places, airplay, level, words):
    server = speaking_socket(places.runtime, json.dumps({"receiver": {"airplay": airplay}}).encode() + b"\n")
    try:
        (finding,) = doctor.check_airplay(places)
    finally:
        server.close()
    assert finding.level == level and words in finding.what + finding.advice


@pytest.mark.parametrize("line", [b"[]\n", b"not json\n", b'{"receiver": {"airplay": {"enabled": true}}}\n'])
def test_a_receiver_that_does_not_say_is_left_alone(places, line):
    assert doctor.check_airplay(places) == []  # nothing listens
    server = speaking_socket(places.runtime, line)
    try:
        assert doctor.check_airplay(places) == []
    finally:
        server.close()


@pytest.mark.parametrize(
    ("sound", "level", "words"),
    [
        ({"output": "free", "apps": [], "message": None}, "ok", "has the sound output"),
        (
            {"output": "busy", "apps": ["Stremio TV"], "message": "Stremio TV did not let go."},
            "warn",
            "let go",
        ),
    ],
)
def test_whether_the_cast_has_the_sound_output(places, sound, level, words):
    server = speaking_socket(places.runtime, json.dumps({"sound": sound}).encode() + b"\n")
    try:
        (finding,) = doctor.check_sound_hold(places)
    finally:
        server.close()
    assert finding.level == level and words in finding.what


@pytest.mark.parametrize("line", [b"[]\n", b'{"sound": null}\n', b"{}\n"])
def test_no_cast_with_sound_is_nothing_to_report(places, line):
    server = speaking_socket(places.runtime, line)
    try:
        assert doctor.check_sound_hold(places) == []
    finally:
        server.close()


# -- mirroring and the network -------------------------------------------------------------------

LOOPBACK = doctor.Interface("lo", "network", [ipaddress.ip_interface("127.0.0.1/8")])
NOWHERE = doctor.Interface(
    "gone0", "network", [ipaddress.ip_interface("192.0.2.77/24")]
)  # not this machine's


def test_the_interfaces_of_this_machine_are_the_ones_the_webrtc_library_offers(tmp_path):
    from aioice.ice import get_host_addresses

    offered = {ipaddress.ip_address(a) for a in get_host_addresses(use_ipv4=True, use_ipv6=True)}
    cards = doctor.interfaces(tmp_path)
    found = {a.ip for card in cards for a in card.addresses}
    assert found <= offered
    # The library also lists other loopback addresses and interfaces that are down.
    names = {name for _, name in socket.if_nameindex()}
    assert {card.name for card in cards} <= names and {card.kind for card in cards} <= {"network"}
    assert all(a.network.prefixlen > 0 for card in cards for a in card.addresses)


def test_interfaces_that_cannot_be_read(monkeypatch):
    class Libc:
        class freeifaddrs:
            argtypes = None

        @staticmethod
        def getifaddrs(pointer):
            return -1

    monkeypatch.setattr(doctor.ctypes, "CDLL", lambda name, use_errno: Libc)
    assert doctor.interfaces() == []


def test_udp_ports_are_opened_as_the_receiver_does(monkeypatch):
    assert doctor.check_udp([LOOPBACK]) == []  # mirroring never uses it
    monkeypatch.setattr(doctor, "is_lan", lambda address: True)  # loopback and TEST-NET stand in
    assert levels(doctor.check_udp([LOOPBACK])) == [
        ("ok", "UDP ports for mirroring can be opened on every address")
    ]
    assert levels(doctor.check_udp([LOOPBACK, NOWHERE])) == [
        ("warn", "No UDP port for mirroring could be opened on gone0")
    ]
    assert levels(doctor.check_udp([NOWHERE])) == [
        ("fail", "No UDP port for mirroring could be opened on gone0")
    ]
    assert doctor.check_udp([]) == []


def test_udp_ports_of_the_owners_range(monkeypatch):
    monkeypatch.setattr(doctor, "is_lan", lambda address: True)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as taken:
        taken.bind(("127.0.0.1", 0))
        port = taken.getsockname()[1]
        [full] = doctor.check_udp([LOOPBACK], f"{port}-{port}")
        assert full.level == "fail" and f"every port of {port}-{port} is taken" in full.advice
    assert levels(doctor.check_udp([LOOPBACK], f"{port}-{port}")) == [
        ("ok", "UDP ports for mirroring can be opened on every address")
    ]


def test_the_receiver_on_the_network_address(monkeypatch):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    monkeypatch.setattr(doctor, "is_lan", lambda address: True)  # loopback and TEST-NET stand in
    assert levels(doctor.check_lan_listener([LOOPBACK], port)) == [
        ("ok", f"The receiver listens on the TV's network address too (port {port})")
    ]
    monkeypatch.setattr(doctor, "listening", lambda host, port: host == "127.0.0.1")
    [only_here] = doctor.check_lan_listener([NOWHERE], port)
    assert only_here.level == "warn" and "native_host" in only_here.advice
    assert doctor.check_lan_listener([], port) == []
    listener.close()


def test_the_systems_units_are_asked_not_the_users(home, tmp_path, monkeypatch):
    assert doctor.system_unit_active("firewalld.service") is False
    monkeypatch.setenv("STUB_FIREWALL", "active")
    assert doctor.system_unit_active("nftables.service") is True
    assert home.log.read_text().splitlines() == ["is-active firewalld.service", "is-active nftables.service"]
    monkeypatch.setenv("STUB_FIREWALL", "Failed to connect to bus")
    assert doctor.system_unit_active("firewalld.service") is None
    broken = stub(tmp_path / "broken", "systemctl", "")
    broken.write_text("#!/nonexistent/interpreter\n")
    monkeypatch.setenv("PATH", str(broken.parent))
    assert doctor.system_unit_active("firewalld.service") is None
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert doctor.system_unit_active("firewalld.service") is None


def test_aiortc_is_loaded_with_the_receivers_own_python(places, tmp_path):
    missing = ("warn", "aiortc is missing or does not load: phones cannot mirror their screen")
    assert levels(doctor.check_webrtc(doctor.NATIVE, places)) == [missing]  # no such install
    python = stub(places.data / "current/bin", "python", 'echo "$2" >&2; echo 1.18.0\n')
    assert levels(doctor.check_webrtc(doctor.NATIVE, places)) == [
        ("ok", "aiortc 1.18.0 loads: phones can mirror their screen")
    ]
    stub(python.parent, "python", "echo ModuleNotFoundError >&2; exit 1\n")
    assert levels(doctor.check_webrtc(doctor.NATIVE, places)) == [missing]
    [inside] = doctor.check_webrtc(doctor.SANDBOX, places)  # this test's own Python has it
    assert inside.level == "ok" and inside.what.endswith(" loads: phones can mirror their screen")
    files = tmp_path / "flatpak"
    assert levels(doctor.check_webrtc(doctor.FLATPAK, places, lambda: None)) == [missing]
    site = files / "files/lib/python3.13/site-packages"
    (site / "aiortc-1.18.0.dist-info").mkdir(parents=True)
    (site / "aiortc").mkdir()
    (site / "aiortc/__init__.py").write_text("")
    assert levels(doctor.check_webrtc(doctor.FLATPAK, places, lambda: files)) == [
        ("ok", "aiortc 1.18.0 is in the Flatpak: phones can mirror their screen")
    ]


def test_the_library_that_plays_a_phones_sound(monkeypatch):
    asked = []
    monkeypatch.setattr(doctor.ctypes, "CDLL", asked.append)
    assert levels(doctor.check_pulse(doctor.NATIVE)) == [
        ("ok", "libpulse-simple loads: a phone's sound can play while it mirrors")
    ]
    assert asked == ["libpulse-simple.so.0"]  # as couchloom_media.mirror_audio

    def nowhere(name):
        raise OSError(f"{name}: cannot open shared object file")

    monkeypatch.setattr(doctor.ctypes, "CDLL", nowhere)
    [missing] = doctor.check_pulse(doctor.SANDBOX)
    assert missing.level == "warn" and "without its sound" in missing.what
    assert doctor.check_pulse(doctor.FLATPAK) == []  # its runtime's, not the host's


def test_the_sound_output(tmp_path, monkeypatch):
    def sound(folder, **commands):
        for name, script in commands.items():
            stub(tmp_path / folder, name, script)
        monkeypatch.setenv("PATH", str(tmp_path / folder))
        [finding] = doctor.check_sound()
        return finding.level, finding.what

    silent = ("warn", "The sound server (PipeWire or PulseAudio) does not answer")
    assert sound("none")[1].startswith("Could not check the sound output")
    assert sound("hdmi", pactl="echo alsa_output.pci-0000_04_00.1.hdmi-stereo\n") == (
        "ok",
        "The TV has a sound output (HDMI)",
    )
    # A Bluetooth output's name is its address: never printed.
    assert sound("bt", pactl="echo bluez_output.AA_BB_CC_DD_EE_FF.1\n") == ("ok", "The TV has a sound output")
    assert sound("dummy", pactl="echo auto_null\n") == ("warn", "No sound output")
    assert sound("down", pactl="echo Connection refused >&2; exit 1\n") == silent
    # pactl does not answer, wpctl does
    both = {"pactl": "exit 1\n", "wpctl": 'echo "id 50, type PipeWire:Interface:Node"\n'}
    assert sound("both", **both) == ("ok", "The TV has a sound output")
    (tmp_path / "down/pactl").write_text("#!/nonexistent/interpreter\n")
    assert sound("down") == silent


def test_the_route_to_a_phone(monkeypatch):
    phone = ipaddress.ip_address("127.0.0.1")
    assert doctor.route_source(phone) == (phone, 0)

    class NoRoute(socket.socket):
        def connect(self, address):
            raise OSError(errno.ENETUNREACH, "Network is unreachable")

    monkeypatch.setattr(socket, "socket", NoRoute)
    assert doctor.route_source(phone) == (None, errno.ENETUNREACH)


def test_ping_answers_and_silence(tmp_path, monkeypatch):
    phone = ipaddress.ip_address("192.0.2.50")

    def answer(folder, script):
        monkeypatch.setenv("PATH", str(stub(tmp_path / folder, "ping", script).parent))
        return doctor.ping(phone)

    assert answer("yes", f'[ "$*" = "-n -c 3 -W 2 {phone}" ]\n') is True
    assert answer("no", "exit 1\n") is False
    assert answer("refused", "exit 2\n") is None  # not allowed here: not an answer
    (tmp_path / "no/ping").write_text("#!/nonexistent/interpreter\n")
    monkeypatch.setenv("PATH", str(tmp_path / "no"))
    assert doctor.ping(phone) is None
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert doctor.ping(phone) is None


def test_the_command_line_with_a_phones_address(home, capsys, monkeypatch):
    monkeypatch.setattr(doctor, "ping", lambda address: None)
    arguments = ["--offline", "--json", "--native-port", "1", "--browser-port", "1"]
    doctor.run([*arguments, "--peer", "127.0.0.1"])
    findings = {f["what"]: f["level"] for f in json.loads(capsys.readouterr().out)}
    assert "Not checked: whether mirroring's UDP gets from the phone to the TV" in findings
    doctor.run(arguments)
    assert "ping" not in capsys.readouterr().out


HEALTH = {
    "version": "1.73.7",
    "running_since": "2026-12-23T18:00:02Z",
    "checked_at": "2026-12-23T19:00:00Z",
    "restarts": 1,
    "last_exit": {"at": "2026-12-23T18:00:00Z", "reason": "not_answering", "status": -15},
}


@pytest.mark.parametrize(
    "changes, health, level, words",
    [
        (
            {"reachable": True},
            HEALTH,
            "ok",
            ["1.73.7", "since 2026-12-23T18:00:02Z", "working 2026-12"],
        ),
        ({"reachable": True}, HEALTH, "ok", ["again 1 times", "(not_answering, exit status -15)"]),
        (
            {"reachable": False, "reason": "failing"},
            {"version": None, "running_since": None, "checked_at": None, "restarts": 5, "last_exit": None},
            "warn",
            ["unknown version", "not running", "not found working yet", "again 5 times"],
        ),
    ],
)
def test_airplay_says_since_when_it_runs(places, changes, health, level, words):
    airplay = {"available": True, "enabled": True, **changes, "health": health}
    server = speaking_socket(places.runtime, json.dumps({"receiver": {"airplay": airplay}}).encode() + b"\n")
    try:
        first, second = doctor.check_airplay(places)
    finally:
        server.close()
    assert second.level == level and all(word in second.what for word in words)
    assert first.level == level and (level == "ok" or "--airplay-log" in first.advice)


def test_the_airplay_log_is_printed_on_request(places, capsys, monkeypatch):
    monkeypatch.setattr(doctor.Places, "from_env", classmethod(lambda cls, env=None, kind="": places))
    assert doctor.run(["--airplay-log", "--install", "native"]) == 1
    assert "journalctl --user -t couchloom-uxplay" in capsys.readouterr().err
    log = {"lines": [{"at": "2026-12-23T18:00:02Z", "text": "UxPlay 1.73.7 started"}], "left_out": 7}
    asked = []

    def answer():
        client, _ = server.accept()
        with client:
            asked.append(json.loads(client.makefile("rb").readline())["command"])
            client.sendall(json.dumps({"id": 1, "ok": True, "result": log}).encode() + b"\n")

    places.runtime.mkdir(parents=True, exist_ok=True)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(places.runtime / "ui.sock"))
        server.listen()
        threading.Thread(target=answer, daemon=True).start()
        assert doctor.run(["--airplay-log", "--install", "native"]) == 0
    assert asked == ["airplay.log"]
    assert capsys.readouterr().out.splitlines() == [
        "2026-12-23T18:00:02Z UxPlay 1.73.7 started",
        "(7 other lines of UxPlay left out)",
    ]
