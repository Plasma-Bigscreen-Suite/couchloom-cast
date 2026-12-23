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


class Detector:
    """aiortc's estimator as far as ours looks at it."""

    ssrcs = (7,)

    def __init__(self) -> None:
        self.slow = False
        self.detector = SimpleNamespace(state=self.state)

    def state(self):
        from aiortc.rate import BandwidthUsage

        return BandwidthUsage.OVERUSING if self.slow else BandwidthUsage.NORMAL

    def add(self, **packet) -> None:
        self.last = packet


class Phone:
    """Packets of 1200 bytes over a link: ``sends`` pictures, and what the TV answered to them."""

    def __init__(self, estimator, link: float) -> None:
        self.estimator = estimator
        self.link = link  # bits per second
        self.free = 0.0  # when the link has carried everything so far
        self.told: list[tuple[float, int]] = []

    def sends(self, start: float, stop: float, rate, fps: int = 30, first: float = 1, leaves=50e6) -> None:
        """``rate``: bits per second, or what makes it from the TV's last answer. ``first``: how many
        times larger the first picture is. ``leaves``: how fast packets leave the phone."""
        for n in range(round((stop - start) * fps)):
            at = start + n / fps
            bits = rate(self.told[-1][1]) if callable(rate) else rate
            for k in range(max(1, round(bits / fps * (first if n == 0 else 1) / 9600))):
                sent = at + k * 9600 / leaves
                self.free = max(self.free, sent) + 9600 / self.link
                answer = self.estimator.add(
                    arrival_time_ms=round(self.free * 1000) + 5,
                    abs_send_time=int(sent * (1 << 18)) % (1 << 24),
                    payload_size=1200,
                    ssrc=7,
                )
                if answer:
                    self.told.append((self.free, answer[0]))

    def between(self, start: float, stop: float) -> list[int]:
        return [value for at, value in self.told if start <= at < stop]


def test_a_quiet_phone_is_not_told_to_slow_down():
    link = Detector()
    phone = Phone(LanBitrateEstimator(link), 100e6)
    phone.sends(0, 10, 60_000, fps=4)  # a still screen
    first = phone.told[0]
    assert first[0] < 0.1 and first[1] >= LanBitrateEstimator.START  # at once, not after three seconds
    values = [value for _, value in phone.told]
    assert values == sorted(values) and values[-1] == LanBitrateEstimator.CEILING
    assert len(values) <= 21  # two messages a second are enough
    assert link.last["payload_size"] == 1200


def test_a_full_link_slows_the_phone_down_and_lets_it_recover():
    link = Detector()
    estimator = LanBitrateEstimator(link)
    phone = Phone(estimator, 4e6)
    phone.sends(0, 1, 4e6)
    link.slow = True
    phone.sends(1, 1.2, 4e6)
    assert estimator.cuts == 1  # at once, and one cut has to work its way through first
    assert estimator.estimate == pytest.approx(3.4e6, rel=0.02)  # 85% of what arrives
    phone.link = 1e6
    phone.sends(1.5, 2.5, 1e6)
    assert estimator.estimate == LanBitrateEstimator.FLOOR  # never less than a screen needs
    link.slow = False
    phone.link = 50e6
    phone.sends(3.5, 6, 1e6)
    assert estimator.estimate > 1.5 * LanBitrateEstimator.FLOOR


def test_too_few_packets_say_nothing_about_the_link():
    link = Detector()
    link.slow = True
    estimator = LanBitrateEstimator(link)
    Phone(estimator, 100e6).sends(0, 5, 60_000, fps=4)
    assert estimator.cuts == 0


@pytest.mark.parametrize(("rate", "least"), [(4e6, 6e6), (8e6, 7e6)])
def test_a_burst_after_a_still_screen_is_not_punished(rate, least):
    """The phone's encoder makes several times its target at first; the link carries 10 Mbit/s."""
    phone = Phone(LanBitrateEstimator(), 10e6)
    phone.sends(0, 20, 150_000, fps=4)
    phone.sends(20, 30, rate, first=8)
    assert min(phone.between(20, 30)) > least  # it was told 3.7 for seconds


def test_a_phone_that_sends_too_much_anyway_is_told_what_the_link_carries():
    estimator = LanBitrateEstimator()
    phone = Phone(estimator, 10e6)
    phone.sends(0, 10, 150_000, fps=4)
    phone.sends(10, 13, 20e6)  # its encoder overshoots, whatever it is told
    assert phone.told[-1][1] == pytest.approx(8.5e6, rel=0.05)  # and no lower each time
    phone.sends(13, 25, lambda allowed: min(allowed, 6e6))  # then it listens
    assert phone.free < 25.1 and min(phone.between(13, 25)) > 6e6


def test_send_times_wrap_and_may_go_back():
    estimator = LanBitrateEstimator()
    phone = Phone(estimator, 50e6)
    phone.sends(0, 140, 1e6, fps=10)
    assert estimator.cuts == 0
    estimator.add(
        arrival_time_ms=140_010, abs_send_time=int(139.95 * (1 << 18)) % (1 << 24), payload_size=9, ssrc=7
    )
    assert not estimator.overusing()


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
