"""Which addresses and ports mirroring uses, and how fast the phone is told to send."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from couchloom_media import mirror_net
from couchloom_media.mirror_net import (
    LanBitrateEstimator,
    install_estimator,
    interface_addresses,
    lan_address,
    lan_addresses,
    parse_ports,
    tune_answer,
)


@pytest.mark.parametrize(
    ("host", "lan"),
    [
        ("192.168.1.20", True),
        ("10.4.0.9", True),
        ("172.20.0.3", True),
        ("169.254.10.1", True),
        ("fe80::1", True),
        ("fe80::1%eth0", True),
        ("fd12::5", True),
        ("abcd-1234.local", True),
        ("::ffff:192.168.1.20", True),
        ("::ffff:8.8.8.8", False),
        ("8.8.8.8", False),
        ("2001:4860:4860::8888", False),
        ("100.64.0.7", False),  # carrier-grade NAT, and where some VPNs live
        ("127.0.0.1", False),
        ("0.0.0.0", False),
        ("192.0.2.1", False),  # documentation range: private for ``ipaddress``, but not a home network
        ("example.org", False),
    ],
)
def test_lan_rules(host, lan):
    assert lan_address(host) is lan


def test_the_tv_offers_home_addresses_of_real_interfaces_only():
    everything = [
        ("eno1", "192.168.30.43"),
        ("eno1", "2001:db8::43"),
        ("eno1", "fd12::43"),
        ("docker0", "172.17.0.1"),
        ("br-4f2a", "172.18.0.1"),
        ("wg0", "10.8.0.2"),
        ("tailscale0", "100.64.0.7"),
    ]
    assert lan_addresses(everything) == ["192.168.30.43", "fd12::43"]
    # Inside a container the only home address may be on such an interface: better than none.
    assert lan_addresses([("veth1", "10.0.2.100"), ("veth1", "2001:db8::1")]) == ["10.0.2.100"]
    assert lan_addresses([("eno1", "2001:db8::43")]) == []


def test_interface_addresses_leave_out_scoped_ipv6(monkeypatch):
    import ifaddr

    def ip(value):
        return SimpleNamespace(ip=value)

    adapter = SimpleNamespace(
        nice_name="eno1", ips=[ip("192.168.30.43"), ip(("fe80::1", 0, 2)), ip(("fd12::43", 0, 0))]
    )
    monkeypatch.setattr(ifaddr, "get_adapters", lambda: [adapter])
    assert interface_addresses() == [("eno1", "192.168.30.43"), ("eno1", "fd12::43")]


def test_a_port_range_is_checked():
    assert parse_ports(None) is None
    assert parse_ports("47800-47819") == (47800, 47819) and parse_ports(" 5000 - 5000 ") == (5000, 5000)
    for bad in ("47800", 47800, "a-b", "80-90", "47819-47800", "60000-70000", ["1-2"]):
        with pytest.raises(ValueError):
            parse_ports(bad)


# -- the bitrate ----------------------------------------------------------------------------------


class Link:
    """aiortc's estimator as far as ours looks at it."""

    ssrcs = (7,)

    def __init__(self) -> None:
        self.slow = False
        self.arriving: int | None = 4_000_000
        self.detector = SimpleNamespace(state=self.state)
        self.incoming_bitrate = SimpleNamespace(rate=lambda now: self.arriving)

    def state(self):
        from aiortc.rate import BandwidthUsage

        return BandwidthUsage.OVERUSING if self.slow else BandwidthUsage.NORMAL

    def add(self, **packet) -> None:
        self.last = packet


def told(estimator, now: int):
    answer = estimator.add(arrival_time_ms=now, abs_send_time=1, payload_size=1000, ssrc=7)
    return answer and answer[0]


def test_a_quiet_phone_is_not_told_to_slow_down():
    link = Link()
    link.arriving = 60_000  # a still screen
    estimator = LanBitrateEstimator(link)
    first = told(estimator, 0)
    assert first >= LanBitrateEstimator.START  # from the first packet, not after three seconds
    assert told(estimator, 100) is None  # two messages a second are enough
    values = [told(estimator, now) for now in range(500, 10_000, 500)]
    assert all(value >= first for value in values)
    assert values[-1] == LanBitrateEstimator.CEILING
    assert link.last["payload_size"] == 1000


def test_a_full_link_slows_the_phone_down_and_lets_it_recover():
    link = Link()
    estimator = LanBitrateEstimator(link)
    told(estimator, 0)
    link.slow = True
    assert told(estimator, 100) == 3_400_000  # at once: 85% of what arrives
    link.arriving = 2_000_000
    assert told(estimator, 200) is None  # one cut has not worked its way through yet
    assert told(estimator, 600) == 1_700_000
    link.arriving = 100_000
    assert told(estimator, 1200) == LanBitrateEstimator.FLOOR  # never less than a screen needs
    assert estimator.cuts == 3
    link.arriving = None  # nothing measured: no reason to change anything
    assert told(estimator, 1800) == LanBitrateEstimator.FLOOR
    link.slow = False
    assert told(estimator, 2100) is None
    assert told(estimator, 2300) > LanBitrateEstimator.FLOOR


def test_another_aiortc_keeps_its_own_estimate(caplog):
    caplog.set_level(logging.WARNING)
    assert install_estimator(SimpleNamespace()) is None
    assert "no bitrate estimate to replace" in caplog.text
    receiver = SimpleNamespace(_RTCRtpReceiver__remote_bitrate_estimator=object())
    estimator = install_estimator(receiver)
    assert receiver._RTCRtpReceiver__remote_bitrate_estimator is estimator
    assert not estimator.overusing()  # aiortc's real detector


def test_the_answer_tells_the_encoder_where_to_start():
    answer = "\r\n".join(
        [
            "v=0",
            "a=rtpmap:96 VP8/90000",
            "a=rtpmap:97 rtx/90000",
            "a=fmtp:97 apt=96",
            "a=rtpmap:99 H264/90000",
            "a=fmtp:99 packetization-mode=1",
            "a=rtpmap:111 opus/48000/2",
            "",
        ]
    )
    hint = (
        f"x-google-start-bitrate={mirror_net.START_BITRATE // 1000};"
        f"x-google-max-bitrate={mirror_net.MAX_BITRATE // 1000}"
    )
    assert tune_answer(answer).split("\r\n") == [
        "v=0",
        "a=rtpmap:96 VP8/90000",
        f"a=fmtp:96 {hint}",
        "a=rtpmap:97 rtx/90000",
        "a=fmtp:97 apt=96",
        "a=rtpmap:99 H264/90000",
        f"a=fmtp:99 packetization-mode=1;{hint}",
        "a=rtpmap:111 opus/48000/2",
        "a=fmtp:111 stereo=1;maxaveragebitrate=128000;useinbandfec=1",
        "",
    ]
