"""The doctor's rules without the machine: what each answer of systemd and each date means."""

import datetime as dt
import errno
import ipaddress
import os
import sys
from pathlib import Path

import couchloom_cast_doctor as doctor
import pytest


def test_a_finding_prints_its_advice_on_the_next_line():
    assert doctor.Finding("ok", "mpv is installed").line() == "ok    mpv is installed"
    assert doctor.Finding("fail", "Nothing listens", "Restart it").line() == (
        "fail  Nothing listens\n      → Restart it"
    )


def test_places_follow_the_xdg_folders():
    places = doctor.Places.from_env(
        {
            "HOME": "/srv/tv",
            "XDG_CONFIG_HOME": "/srv/tv/conf",
            "XDG_DATA_HOME": "/srv/tv/data",
            "XDG_RUNTIME_DIR": "/srv/run",
        }
    )
    assert places == doctor.Places(
        Path("/srv/tv/conf/couchloom-cast"),
        Path("/srv/tv/data/couchloom-cast"),
        Path("/srv/run/couchloom-cast"),
    )
    defaults = doctor.Places.from_env({"HOME": "/srv/tv"})
    assert defaults.config == Path("/srv/tv/.config/couchloom-cast")
    assert defaults.data == Path("/srv/tv/.local/share/couchloom-cast")
    assert defaults.runtime == Path(f"/run/user/{os.getuid()}/couchloom-cast")


def test_days_left_counts_whole_days():
    now = dt.datetime(2026, 12, 21, 12, tzinfo=dt.UTC)
    assert doctor.days_left(now + dt.timedelta(days=3, hours=23), now) == 3
    assert doctor.days_left(now - dt.timedelta(hours=1), now) == -1


@pytest.mark.parametrize(
    ("active", "enabled", "expected"),
    [
        ("active", "enabled", [("ok", "The receiver (couchloom-castd) is running")]),
        ("active", "static", [("ok", "The receiver (couchloom-castd) is running")]),
        (
            "active",
            "disabled",
            [
                ("ok", "The receiver (couchloom-castd) is running"),
                ("warn", "The receiver does not start with the session"),
            ],
        ),
        ("failed", "enabled", [("fail", "The receiver is not running (failed)")]),
        ("unavailable", "unavailable", [("warn", "systemd --user is not available here")]),
    ],
)
def test_service_states(monkeypatch, active, enabled, expected):
    answers = {"is-active": active, "is-enabled": enabled}
    monkeypatch.setattr(doctor, "systemctl", lambda command, unit: answers[command])
    assert [(f.level, f.what) for f in doctor.check_service()] == expected


# -- the Flatpak ---------------------------------------------------------------------------------

APP_ID = "io.github.plasmabigscreensuite.CouchloomCast"


def test_places_of_the_flatpak_seen_from_the_host():
    places = doctor.Places.from_env(
        {"HOME": "/srv/tv", "XDG_CONFIG_HOME": "/srv/tv/conf", "XDG_RUNTIME_DIR": "/srv/run"},
        kind=doctor.FLATPAK,
    )
    var = Path(f"/srv/tv/.var/app/{APP_ID}")
    assert places == doctor.Places(
        var / "config/couchloom-cast",
        var / "data/couchloom-cast",
        Path(f"/srv/run/app/{APP_ID}/couchloom-cast"),
    )


def test_places_inside_the_flatpak():
    var = f"/srv/tv/.var/app/{APP_ID}"
    env = {
        "HOME": "/srv/tv",
        "XDG_CONFIG_HOME": f"{var}/config",
        "XDG_DATA_HOME": f"{var}/data",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        "FLATPAK_ID": APP_ID,
    }
    places = doctor.Places.from_env(env, kind=doctor.SANDBOX)
    assert places.config == Path(f"{var}/config/couchloom-cast")
    assert places.runtime == Path(f"/run/user/1000/app/{APP_ID}/couchloom-cast")
    del env["FLATPAK_ID"]
    assert doctor.Places.from_env(env, kind=doctor.SANDBOX).runtime == places.runtime


def test_which_install_is_checked(tmp_path):
    env = {"HOME": str(tmp_path)}
    nowhere, there = (lambda: None), (lambda: tmp_path / "files-of-the-flatpak")
    info = tmp_path / ".flatpak-info"
    assert doctor.install_kind(env, info, nowhere) == doctor.NATIVE  # nothing installed: the default
    assert doctor.install_kind(env, info, there) == doctor.FLATPAK
    (tmp_path / ".local/share/couchloom-cast/current").mkdir(parents=True)
    assert doctor.install_kind(env, info, there) == doctor.NATIVE  # the per-user install wins
    info.write_text(f"[Application]\nname={APP_ID}\n")
    assert doctor.install_kind(env, info, there) == doctor.SANDBOX


def test_the_flatpaks_receiver_advice_says_how_to_set_up_the_service(monkeypatch):
    monkeypatch.setattr(doctor, "systemctl", lambda command, unit: "inactive")
    [stopped, _not_enabled] = doctor.check_service(doctor.FLATPAK)
    assert stopped.level == "fail" and "No service yet?" in stopped.advice
    # `flatpak run` leaves the unit's control group, so `-u` alone would miss the receiver's own lines
    assert "journalctl --user _COMM=couchloom-castd" in stopped.advice
    assert (
        f"flatpak run --command=cat {APP_ID} /app/share/couchloom-cast/couchloom-castd.service"
        in stopped.advice
    )
    [native, _] = doctor.check_service(doctor.NATIVE)
    assert "No service yet?" not in native.advice


def test_inside_the_flatpak_the_receiver_is_judged_by_its_socket(monkeypatch, tmp_path):
    places = doctor.Places(tmp_path / "c", tmp_path / "d", tmp_path / "r")
    monkeypatch.setattr(doctor, "ui_answers", lambda sock: sock == tmp_path / "r/ui.sock")
    assert [(f.level, f.what) for f in doctor.check_service(doctor.SANDBOX, places)] == [
        ("ok", "The receiver (couchloom-castd) is running")
    ]
    monkeypatch.setattr(doctor, "ui_answers", lambda sock: False)
    [stopped] = doctor.check_service(doctor.SANDBOX, places)
    assert stopped.level == "fail" and "outside the app" in stopped.advice
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("FLATPAK_ID", APP_ID)
    asked = []
    monkeypatch.setattr(doctor, "ui_answers", lambda sock: asked.append(sock))
    doctor.check_service(doctor.SANDBOX)
    assert asked == [tmp_path / f"run/app/{APP_ID}/couchloom-cast/ui.sock"]


def test_the_flatpaks_own_ui_module_and_mpv(tmp_path):
    files = tmp_path / "files-of-the-flatpak"
    there = lambda: files  # noqa: E731
    assert doctor.check_ui_module(kind=doctor.FLATPAK, location=lambda: None)[0].level == "fail"
    assert doctor.check_ui_module(kind=doctor.FLATPAK, location=there)[0].level == "fail"
    assert doctor.check_players(doctor.FLATPAK, location=there)[0].level == "warn"
    (files / "files/lib/qml/org/kde/bigscreen/ui").mkdir(parents=True)
    (files / "files/lib/qml/org/kde/bigscreen/ui/qmldir").write_text("module org.kde.bigscreen.ui\n")
    (files / "files/bin").mkdir(parents=True)
    (files / "files/bin/mpv").write_text("")
    assert doctor.check_ui_module(kind=doctor.FLATPAK, location=there) == [
        doctor.Finding("ok", "KDE Bigscreen UI is in the Flatpak")
    ]
    assert doctor.check_players(doctor.FLATPAK, location=there) == [
        doctor.Finding("ok", "mpv is in the Flatpak (direct videos, files and mirroring)")
    ]


def bundle(root: Path, version: str, python: str = "python3.12", module: bool = True) -> None:
    site = root / "lib" / python / "site-packages"
    (site / f"yt_dlp-{version}.dist-info").mkdir(parents=True)
    if module:
        (site / "yt_dlp").mkdir()
        (site / "yt_dlp" / "__init__.py").write_text("")


def test_yt_dlp_is_reported_with_its_version_for_each_install(tmp_path):
    places = doctor.Places(tmp_path / "conf", tmp_path / "data", tmp_path / "run")
    [missing] = doctor.check_extractor(doctor.NATIVE, places)
    assert missing.level == "warn" and "open in the web browser" in missing.what
    assert missing.advice == "Install the latest release: couchloom-cast-update --now"
    bundle(places.data / "current", "2026.12.12")
    assert doctor.check_extractor(doctor.NATIVE, places) == [
        doctor.Finding("ok", "yt-dlp 2026.12.12 is bundled: Twitch and Vimeo links play in the video player")
    ]
    files = tmp_path / "flatpak"
    assert doctor.check_extractor(doctor.FLATPAK, location=lambda: None)[0].level == "warn"
    bundle(files / "files", "2026.12.31", "python3.13", module=False)  # metadata without the module
    assert doctor.check_extractor(doctor.FLATPAK, location=lambda: files)[0].level == "warn"
    bundle(tmp_path / "app", "2027.01.05", "python3.13")
    [inside] = doctor.check_extractor(doctor.SANDBOX, app=tmp_path / "app")
    assert inside.what.startswith("yt-dlp 2027.01.05 is bundled")
    assert doctor.package_version([tmp_path / "nowhere"], "yt_dlp") is None


# -- mirroring and the network -------------------------------------------------------------------


def card(name, *addresses, kind="network"):
    return doctor.Interface(name, kind, [ipaddress.ip_interface(a) for a in addresses])


def said(findings):
    return [(f.level, f.what) for f in findings]


def test_the_addresses_mirroring_offers_without_printing_public_ones():
    lan = card("eno1", "192.168.1.20/24", "fd00:1::20/64", "2001:db8::20/64", "203.0.113.9/24")
    [offered] = doctor.check_interfaces([lan])
    assert offered.level == "ok"
    assert offered.what == (
        "Mirroring offers phones eno1: IPv4 192.168.1.20; 1 other IPv4 address(es), not offered; "
        "IPv6 fd00:1::20; 1 other IPv6 address(es), not offered"
    )


def test_a_tv_without_a_network_or_a_private_ipv4_address():
    assert said(doctor.check_interfaces([])) == [("fail", "The TV has no network address")]
    [_, no_ipv4] = doctor.check_interfaces([card("eno1", "fd00:1::20/64")])
    assert (no_ipv4.level, no_ipv4.what) == ("warn", "The TV has no private IPv4 address")
    assert said(doctor.check_interfaces([card("eno1", "203.0.113.9/24")])) == [
        ("warn", "The TV has no home-network address: phones cannot mirror their screen"),
        ("warn", "The TV has no private IPv4 address"),
    ]


def test_virtual_interfaces_are_offered_only_without_a_real_one():
    virtual = [
        card("docker0", "172.17.0.1/16", kind="bridge"),
        card("wg0", "10.8.0.2/32", kind="tunnel"),
    ]
    real = [card("eno1", "192.168.1.20/24"), card("wlan0", "192.168.2.20/24")]
    assert said(doctor.check_interfaces([*real, *virtual])) == [
        ("ok", "Mirroring offers phones eno1: IPv4 192.168.1.20"),
        ("ok", "Mirroring offers phones wlan0: IPv4 192.168.2.20"),
        ("warn", "The TV is on more than one network: eno1, wlan0"),
    ]
    assert said(doctor.check_interfaces(virtual))[2:] == [
        (
            "warn",
            "Mirroring also offers addresses of virtual interfaces: docker0 (bridge), wg0 (tunnel)",
        ),
    ]


def test_the_network_rules_are_the_receivers_own():
    from couchloom_media import mirror_net

    assert mirror_net.LAN_NETWORKS == doctor.LAN_NETWORKS
    assert mirror_net.VIRTUAL_INTERFACES == doctor.VIRTUAL_INTERFACES


@pytest.mark.parametrize(
    ("text", "ports"),
    [
        (None, None),
        ("{}", None),
        ('{"ports": "47800-47819"}', "47800-47819"),
        ('{"ports": " 47800 - 47800 "}', "47800-47800"),
        ('{"ports": "47819-47800"}', "bad"),
        ('{"ports": "80-90"}', "bad"),
        ('{"ports": "47800-70000"}', "bad"),
        ('{"ports": "47800"}', "bad"),
        ('{"ports": 47800}', "bad"),
        ("[]", "bad"),
        ("{", "bad"),
    ],
)
def test_the_owners_mirroring_ports_are_read_as_the_receiver_reads_them(tmp_path, text, ports):
    from couchloom_media.plugin import mirror_ports

    places = doctor.Places(tmp_path, tmp_path, tmp_path)
    if text is not None:
        (tmp_path / "media").mkdir()
        (tmp_path / "media/mirror.json").write_text(text)
    found, findings = doctor.mirror_ports(places)
    receivers = mirror_ports(tmp_path)
    assert found == (None if receivers is None else "{}-{}".format(*receivers))
    assert found == (None if ports == "bad" else ports)
    assert [f.level for f in findings] == (["warn"] if ports == "bad" else ["ok"] if ports else [])


def test_the_kind_of_an_interface_comes_from_the_kernel(tmp_path):
    for folder in ("docker0/bridge", "br0/bridge", "br0/brif/eno1", "eno1/device", "docker0/brif/veth1"):
        (tmp_path / folder).mkdir(parents=True)
    for name, uevent in (("tun0", ""), ("wg0", "DEVTYPE=wireguard\n"), ("vlan30", "DEVTYPE=vlan\n")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "uevent").write_text(uevent)
    (tmp_path / "tun0/tun_flags").write_text("0x1001\n")
    kinds = {
        n: doctor.interface_kind(n, tmp_path) for n in ("docker0", "br0", "eno1", "tun0", "wg0", "vlan30")
    }
    assert kinds == {
        "docker0": "bridge",
        "br0": "network",  # a real card is one of its ports
        "eno1": "network",
        "tun0": "tunnel",
        "wg0": "tunnel",
        "vlan30": "network",
    }


def test_the_udp_port_range_is_the_kernels(tmp_path):
    assert doctor.udp_ports(tmp_path) == "32768-60999"
    setting = tmp_path / "sys/net/ipv4/ip_local_port_range"
    setting.parent.mkdir(parents=True)
    setting.write_text("40000\t41000\n")
    assert doctor.udp_ports(tmp_path) == "40000-41000"
    assert doctor.udp_ports(tmp_path, "47800-47819") == "47800-47819"  # the owner's own
    [inside] = doctor.check_firewall(doctor.SANDBOX, 8771, proc=tmp_path, ports="47800-47819")
    assert "TCP 8771 and UDP 47800-47819" in inside.advice


def test_ufws_setting(tmp_path):
    conf = tmp_path / "ufw.conf"
    assert doctor.ufw_enabled(conf) is False  # not installed
    conf.write_text("# ENABLED=yes starts it\nENABLED=no\nLOGLEVEL=low\n")
    assert doctor.ufw_enabled(conf) is False
    conf.write_text("ENABLED=yes\n")
    assert doctor.ufw_enabled(conf) is True
    assert doctor.ufw_enabled(tmp_path) is None  # there, but not readable as a file


@pytest.mark.parametrize(
    ("ufw", "units", "level", "what"),
    [
        (False, False, "ok", "ufw, firewalld and nftables are off"),
        (True, False, "warn", "A firewall is on (ufw); its rules cannot be read without root"),
        (True, None, "warn", "A firewall is on (ufw); its rules cannot be read without root"),
        (False, None, "warn", "Could not check the firewall (firewalld, nftables)"),
    ],
)
def test_the_firewall_answer_says_what_is_not_known(monkeypatch, tmp_path, ufw, units, level, what):
    monkeypatch.setattr(doctor, "ufw_enabled", lambda conf: ufw)
    monkeypatch.setattr(doctor, "system_unit_active", lambda unit: units)
    [finding] = doctor.check_firewall(doctor.NATIVE, 8771, proc=tmp_path)
    assert finding.level == level and finding.what.startswith(what)
    if level == "warn":
        assert "TCP 8771 and UDP 32768-60999" in finding.advice


def test_inside_the_flatpak_the_firewall_is_not_guessed(tmp_path):
    [finding] = doctor.check_firewall(doctor.SANDBOX, 8771, proc=tmp_path)
    assert finding.level == "warn" and "cannot be checked from inside" in finding.what


# What /proc/net/tcp holds: 192.168.1.50 connected to port 8771 (2243), another peer on another port,
# and the listener itself.
TCP = """  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000:2243 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 1
   1: 1401A8C0:2243 3201A8C0:C350 01 00000000:00000000 00:00000000 00000000  1000        0 2
   2: 1401A8C0:0016 3301A8C0:C351 01 00000000:00000000 00:00000000 00000000     0        0 3
   3: 1401A8C0:2243 3401A8C0:C352 06 00000000:00000000 00:00000000 00000000     0        0 0
"""


@pytest.mark.skipif(sys.byteorder != "little", reason="the sample is from a little-endian machine")
def test_a_phone_that_is_connected_now(tmp_path):
    def connected(address):
        return doctor.phone_connected(ipaddress.ip_address(address), 8771, tmp_path)

    assert connected("192.168.1.50") is None  # not readable: not known
    (tmp_path / "net").mkdir()
    (tmp_path / "net/tcp").write_text(TCP)
    assert connected("192.168.1.50") is True
    assert connected("192.168.1.51") is False  # connected to ssh
    assert connected("192.168.1.52") is False  # its connection has ended
    assert connected("fd00:1::50") is False  # the receiver listens on IPv4


def peer_findings(monkeypatch, peer, *, source="192.168.1.20", connected=False, pinged=True):
    route = (ipaddress.ip_address(source), 0) if source else (None, errno.ENETUNREACH)
    monkeypatch.setattr(doctor, "route_source", lambda address: route)
    monkeypatch.setattr(doctor, "phone_connected", lambda address, port, proc: connected)
    monkeypatch.setattr(doctor, "ping", lambda address: pinged)
    cards = [card("eno1", "192.168.1.20/24", "fd00:1::20/64")]
    return doctor.check_peer(peer, cards, 8771, Path("/nonexistent"))


UNPROVEN = ("warn", "Not checked: whether mirroring's UDP gets from the phone to the TV")


def test_a_phone_on_the_same_network(monkeypatch):
    assert said(peer_findings(monkeypatch, "192.168.1.50", connected=True)) == [
        ("ok", "The phone is on the TV's own network (through eno1)"),
        ("ok", "The phone is connected to the receiver now (TCP 8771 gets through)"),
        ("ok", "The phone answers a ping from the TV"),
        UNPROVEN,
    ]


def test_a_phone_on_another_vlan(monkeypatch):
    found = peer_findings(monkeypatch, "192.168.7.50", pinged=False)
    assert said(found) == [
        ("warn", "The phone is on another network, reached through a router (through eno1)"),
        ("warn", "The phone is not connected to the receiver at this moment"),
        ("warn", "The phone does not answer a ping"),
        UNPROVEN,
    ]
    assert "TCP 8771 and UDP 32768-60999" in found[0].advice and "enter its address" in found[0].advice
    assert "Not proof of a fault" in found[2].advice


def test_a_phone_that_cannot_be_judged(monkeypatch):
    assert said(peer_findings(monkeypatch, "pixel.local")) == [
        ("fail", "--peer needs the phone's IP address")
    ]
    assert said(peer_findings(monkeypatch, "203.0.113.5", source=None)) == [
        ("warn", "The phone's address is not a home-network one: mirroring does not use it"),
        ("fail", "The TV has no route to the phone (ENETUNREACH)"),
    ]
    unknown = said(peer_findings(monkeypatch, "10.9.0.5", source="10.8.0.2", connected=None, pinged=None))
    assert unknown == [
        ("warn", "The phone is on another network, reached through a router (through another interface)"),
        ("warn", "Could not ping the phone from here"),
        UNPROVEN,
    ]
