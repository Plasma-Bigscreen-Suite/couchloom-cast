"""Browser access rules that need no network: the address, the proxy's address, the configurations."""

from __future__ import annotations

import datetime as dt

import pytest

from couchloom_receiver.browser_access import BrowserAccess, days_left, local_address, plain_address
from couchloom_receiver.config import Settings, check_origin, check_proxy_address
from couchloom_receiver.identity import Identity
from couchloom_receiver.util import ApiError, Clock


@pytest.mark.parametrize(
    "typed, kept",
    [
        ("https://cast.example.org", "https://cast.example.org"),
        (" https://Cast.Example.org/ ", "https://cast.example.org"),
        ("https://cast.example.org:443", "https://cast.example.org"),
        ("https://cast.example.org.:8443/", "https://cast.example.org:8443"),
        ("https://sofá.example.org", "https://xn--sof-gla.example.org"),
        ("https://8.8.8.8", "https://8.8.8.8"),
        ("https://[2606:4700::1111]:8443", "https://[2606:4700::1111]:8443"),
        (None, None),
    ],
)
def test_the_browser_address_is_kept_as_browsers_write_it(typed, kept):
    assert check_origin(typed) == kept


@pytest.mark.parametrize(
    "typed",
    [
        "http://cast.example.org",
        "cast.example.org",
        "https://",
        "https://cast.example.org/tv",
        "https://cast.example.org?x=1",
        "https://cast.example.org#x",
        "https://me:pw@cast.example.org",
        "https://@cast.example.org",
        "https://cast.example.org:0",
        "https://cast.example.org:99999",
        "https://[cast.example.org",
        "https://localhost",
        "https://-cast.example.org",
        "https://cast_tv.example.org",
        "https://cast..example.org",
        "https://10.1.2",
        "https://cast.example.org\nx",
        "https://" + "a" * 250 + ".org",
        "https://" + "ü" * 70 + ".example.org",
        7,
    ],
)
def test_other_addresses_are_refused(typed):
    with pytest.raises(ApiError) as refused:
        check_origin(typed)
    assert refused.value.code == "invalid_request"


@pytest.mark.parametrize("typed", ["https://192.168.1.40", "https://127.0.0.1:8443", "https://[fd00::1]"])
def test_a_private_address_needs_the_receivers_own_switch(tmp_path, typed):
    with pytest.raises(ApiError, match="not an address"):
        check_origin(typed)
    settings = Settings(tmp_path / "settings.json", allow_ip_origin=True)
    assert settings.set("browser.origin", typed) == typed
    assert Settings(tmp_path / "settings.json")["browser.origin"] is None  # off again: not kept


@pytest.mark.parametrize(
    "typed, kept",
    [
        ("192.168.1.5", "192.168.1.5"),
        (" 10.0.0.2 ", "10.0.0.2"),
        ("100.101.102.103", "100.101.102.103"),  # a Tailscale address
        ("::ffff:192.168.1.5", "192.168.1.5"),
        ("FD00::5", "fd00::5"),
        (None, None),
    ],
)
def test_the_proxys_address(typed, kept):
    assert check_proxy_address(typed) == kept


@pytest.mark.parametrize(
    "typed",
    [
        "8.8.8.8",
        "127.0.0.1",
        "169.254.1.1",
        "0.0.0.0",
        "224.0.0.1",
        "fe80::1",
        "192.168.1.0/24",
        "proxy.lan",
        "",
        5,
    ],
)
def test_the_proxy_must_be_one_machine_on_the_home_network(typed):
    with pytest.raises(ApiError):
        check_proxy_address(typed)


def test_renewal_is_overdue_by_the_certificates_own_lifetime():
    now = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)

    def certificate(age, left):
        form = "%b %d %H:%M:%S %Y GMT"
        return {
            "notBefore": (now - dt.timedelta(days=age)).strftime(form),
            "notAfter": (now + dt.timedelta(days=left)).strftime(form),
        }

    assert days_left(certificate(30, 60), now.timestamp()) == (60, False)
    assert days_left(certificate(80, 10), now.timestamp()) == (10, True)
    assert days_left(certificate(3, 3), now.timestamp()) == (3, False)  # a six-day certificate


def test_addresses_are_compared_without_zone_or_mapping():
    assert plain_address("::ffff:192.168.1.5") == "192.168.1.5"
    assert plain_address("fe80::1%eth0") == "fe80::1"
    assert plain_address(None) is None and plain_address("cast.example.org") is None
    assert local_address("127.0.0.1") == "127.0.0.1"
    assert local_address("255.255.255.255") is None  # not a place one can connect to


@pytest.fixture
def access(tmp_path):
    settings = Settings(tmp_path / "settings.json")
    return BrowserAccess(settings, Identity(tmp_path), Clock(), tmp_path, loopback_port=8772, lan_port=8773)


def test_no_configuration_before_the_address_is_set(access):
    with pytest.raises(ApiError, match="Set the browser address first"):
        access.config("caddy")
    with pytest.raises(ApiError, match="caddy, nginx"):
        access.config("apache")
    with pytest.raises(ApiError, match="Set the browser address first"):
        access.start_test()
    view = access.view()
    assert view["state"] == "off" and view["phone"]["setup_url"] is None and view["last"] is None


def test_the_configuration_for_a_proxy_on_this_tv(access):
    access.settings.set("browser.origin", "https://cast.home.example:8443")
    caddy = access.config("caddy")["text"]
    assert caddy.startswith("cast.home.example:8443 {\n")
    assert "\treverse_proxy 127.0.0.1:8772\n}" in caddy and "X-Couchloom-Proxy" not in caddy
    nginx = access.config("nginx")["text"]
    assert "listen 8443 ssl;" in nginx and "server_name cast.home.example;" in nginx
    assert "proxy_pass http://127.0.0.1:8772;" in nginx and "proxy_ssl" not in nginx
    assert not access.path.exists()  # no secret is made for a proxy on this TV


def test_the_configuration_for_a_proxy_on_another_machine(access):
    access.settings.set("browser.origin", "https://cast.home.example")
    access.settings.set("browser.proxy_address", "192.168.1.5")
    caddy, nginx = access.config("caddy")["text"], access.config("nginx")["text"]
    secret = access.secret
    assert f"header_up X-Couchloom-Proxy {secret}" in caddy
    assert f"proxy_set_header X-Couchloom-Proxy {secret};" in nginx
    assert f"trust_der {access.identity.certificate_b64}\n" in caddy  # verified, not skipped
    assert "proxy_ssl_verify on;" in nginx and access.identity.certificate_pem.strip() in nginx
    assert access.path.stat().st_mode & 0o777 == 0o600
    assert secret not in str(access.view())
    access.forget_secret()
    access.forget_secret()  # nothing left to forget
    assert access.secret != secret


def test_the_upstream_address_in_ipv6_and_without_a_network(access, monkeypatch):
    access.settings.set("browser.proxy_address", "fd00::5")
    monkeypatch.setattr("couchloom_receiver.browser_access.local_address", lambda toward: "fd00::40")
    assert access.upstream_url() == "https://[fd00::40]:8773"
    monkeypatch.setattr("couchloom_receiver.browser_access.local_address", lambda toward: None)
    assert access.upstream_url() == "https://couchloom-cast.local:8773"
