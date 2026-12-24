"""The network half of screen mirroring: which addresses and ports are used, and how fast the phone
may send.

**Home network only** (``keep_to_lan``). The TV opens sockets on, and offers, home-network addresses
only (RFC 1918, link-local, IPv6 ULA), never a public address and never one of a container, virtual
machine or VPN interface (unless it has no other). A check from any other address is dropped before
it is answered, so it cannot become a peer-reflexive candidate, and a ``.local`` name that resolves
to any other address is ignored. aioice only takes media from an address it paired after such a
check or candidate, so nothing outside the home network can send any. These are overrides on the one
connection of a session: the library itself is not changed.

**Bandwidth** (``LanBitrateEstimator``, ``tune_answer``). aiortc has no transport-wide congestion
control; it tells the sender how much it may send with REMB messages. Its own estimate starts from
what arrived in the first three seconds and never exceeds 1.5 times what arrives: a phone showing a
quiet screen sends 60 kbit/s, is told it may send no more than about 100, and then needs seconds for
one new screen. (Measured with a libwebrtc sender on an unlimited link: 36 pictures in 20 s; 526
with the estimate here.) What a sender does not use says nothing about the link, so here the
estimate starts at what a home network carries and only goes down when packets queue up on the way.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import random
import re
import socket
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any

LOG = logging.getLogger(__name__)

LAN_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10")
)
# Interfaces no phone is behind: containers, virtual machines, VPNs.
VIRTUAL_INTERFACES = re.compile(
    r"(docker|br-|veth|virbr|vnet|vmnet|vboxnet|lxc|lxd|podman|cni|flannel|cali|tun|tap|wg|tailscale|zt|ppp|utun)",
    re.I,
)


def lan_address(host: str) -> bool:
    """Home-network addresses only (RFC 1918, link-local, IPv6 ULA) or mDNS ``.local`` names.

    ``ipaddress.is_private`` is not used: it also covers documentation and other reserved ranges.
    """
    if host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip.version == net.version and ip in net for net in LAN_NETWORKS)


def interface_addresses() -> list[tuple[str, str]]:
    """(interface, address) of this machine, without loopback and scoped IPv6 (as aioice does)."""
    import ifaddr

    found = []
    for adapter in ifaddr.get_adapters():
        for ip in adapter.ips:
            if isinstance(ip.ip, str):
                found.append((adapter.nice_name, ip.ip))
            elif ip.ip[2] == 0:
                found.append((adapter.nice_name, ip.ip[0]))
    return found


def lan_addresses(interfaces: Iterable[tuple[str, str]]) -> list[str]:
    """The addresses to offer: home-network ones, of real interfaces when there is any."""
    lan = [(name, address) for name, address in interfaces if lan_address(address)]
    real = [address for name, address in lan if not VIRTUAL_INTERFACES.match(name)]
    return real or [address for _name, address in lan]


def parse_ports(value: Any) -> tuple[int, int] | None:
    """``"47800-47819"`` as (first, last); None when absent. Anything else is a ValueError."""
    if value is None:
        return None
    match = re.fullmatch(r"\s*(\d{1,5})\s*-\s*(\d{1,5})\s*", value) if isinstance(value, str) else None
    if not match:
        raise ValueError("ports must look like 47800-47819")
    first, last = int(match[1]), int(match[2])
    if not 1024 <= first <= last <= 65535:
        raise ValueError("ports must be between 1024 and 65535, the lower one first")
    return first, last


async def bind_candidates(
    connection: Any, component: int, addresses: Iterable[str], ports: tuple[int, int]
) -> list[Any]:
    """aioice's host candidates, on a port of ``ports`` instead of any the kernel picks."""
    from aioice.candidate import Candidate, candidate_foundation, candidate_priority
    from aioice.ice import StunProtocol
    from aioice.turn import UDP_SOCKET_BUFFER_SIZE

    loop = asyncio.get_running_loop()
    candidates = []
    for address in addresses:
        choices = list(range(ports[0], ports[1] + 1))
        random.shuffle(choices)
        for port in choices:
            try:
                transport, protocol = await loop.create_datagram_endpoint(
                    lambda: StunProtocol(connection), local_addr=(address, port)
                )
            except OSError:
                continue  # taken
            transport.get_extra_info("socket").setsockopt(
                socket.SOL_SOCKET, socket.SO_RCVBUF, UDP_SOCKET_BUFFER_SIZE
            )
            protocol.local_candidate = Candidate(
                foundation=candidate_foundation("host", "udp", address),
                component=component,
                transport="udp",
                priority=candidate_priority(component, "host"),
                host=address,
                port=port,
                type="host",
            )
            connection._protocols.append(protocol)
            candidates.append(protocol.local_candidate)
            break
        else:
            LOG.warning("No free port in %d-%d for screen mirroring", *ports)
    return candidates


def keep_to_lan(
    connection: Any,
    *,
    ports: tuple[int, int] | None = None,
    interfaces: Callable[[], list[tuple[str, str]]] = interface_addresses,
    refused: Callable[[], None] = lambda: None,
    heard: Callable[[], None] = lambda: None,
) -> None:
    """Hold one aioice ``Connection`` to the home network (see the module's docstring). ``refused`` is
    called for everything turned away, ``heard`` for every packet from the phone, whatever it is."""
    gather = connection.get_component_candidates
    request_received = connection.request_received
    add_remote = connection._add_remote_candidate
    data_received = connection.data_received

    async def lan_candidates(component: int, addresses: list[str], timeout: int = 5) -> list[Any]:
        chosen = lan_addresses(interfaces())
        if ports is not None:
            return await bind_candidates(connection, component, chosen, ports)
        return await gather(component, chosen, timeout)

    def lan_request(message: Any, addr: tuple[str, int], protocol: Any) -> None:
        if lan_address(addr[0]):
            heard()
            request_received(message, addr, protocol)
        else:
            refused()

    def lan_remote(candidate: Any, network_host: str) -> None:
        if lan_address(network_host):
            add_remote(candidate, network_host)
        else:
            refused()

    def any_data(data: bytes, component: int) -> None:
        heard()
        data_received(data, component)

    connection.data_received = any_data
    connection.get_component_candidates = lan_candidates
    connection.request_received = lan_request
    connection._add_remote_candidate = lan_remote


def tell_of_the_end(connection: Any) -> None:
    """Let an aioice ``Connection`` that is closed say so, however late it is asked.

    It answers ``None`` at once then, and aiortc's monitor asks again until it hears of the end: a
    connection that closes just before its monitor starts would keep the whole receiver busy forever."""
    from aioice.ice import ConnectionClosed

    get_event = connection.get_event

    async def event() -> Any:
        return await get_event() or ConnectionClosed()

    connection.get_event = event


# -- how fast the phone may send -------------------------------------------------------------------

START_BITRATE = 4_000_000  # the answer's hint: where the phone's encoder starts
MAX_BITRATE = 16_000_000  # the answer's hint: what one mirrored screen may use at most (1080p60)


class LanBitrateEstimator:
    """What the TV tells the phone it may send (REMB), in place of aiortc's estimate.

    The link is full when aiortc's detector says so (packets arrive ever later than they were sent),
    or when they arrive ``QUEUE_MS`` later than the quickest of the last seconds and it gets no
    better: the detector takes the regular delay of large pictures for noise. Then the estimate drops
    to 85% of what the link carries, but never below ``FLOOR``: a screen cannot be mirrored with less,
    and libwebrtc still slows down by itself when packets are lost. After a second without queueing it
    grows again.

    What the link carries is measured while packets come without a pause, not over a fixed second:
    the first large picture after a still screen would count as almost nothing, and the phone would be
    held to a blurred picture for seconds.
    """

    START = 12_000_000
    FLOOR = 1_500_000
    CEILING = 20_000_000
    INTERVAL_MS = 500  # between messages, and between two steps
    HOLD_MS = 1000  # after a cut, before growing
    QUEUE_MS = 200  # more than Wi-Fi's own unevenness
    QUICKEST_MS = 10_000
    MEASURE_MS = 250
    PAUSE_MS = 50  # nothing for this long: the phone had nothing to send
    ENOUGH = 10  # packets, and
    ENOUGH_MS = 20  # their time, to call it a measurement

    def __init__(self, inner: Any = None) -> None:
        if inner is None:
            from aiortc.rate import RemoteBitrateEstimator

            inner = RemoteBitrateEstimator()
        self.inner = inner
        self.estimate = float(self.START)
        self.cuts = 0
        self._told: int | None = None
        self._cut: int | None = None
        self._run: deque[tuple[int, int]] = deque()  # (arrival, bytes) without a pause
        self._sent: int | None = None  # the last send time, of 24 bits
        self._sent_ms = 0.0
        self._delays: deque[tuple[int, float]] = deque()  # the quickest, for a sliding minimum
        self._queue = 0.0  # ms this packet waited longer than the quickest
        self._queue_at_cut = 0.0

    def overusing(self) -> bool:
        from aiortc.rate import BandwidthUsage

        if self.inner.detector.state() == BandwidthUsage.OVERUSING:
            return True
        return self._queue > self.QUEUE_MS and self._queue >= self._queue_at_cut

    def carried(self) -> float | None:
        """Bits per second, over the packets that came without a pause; None: too few to tell."""
        first, last = self._run[0], self._run[-1]
        if len(self._run) < self.ENOUGH or last[0] - first[0] < self.ENOUGH_MS:
            return None
        return (sum(size for _, size in self._run) - first[1]) * 8000 / (last[0] - first[0])

    def _measure(self, now: int, abs_send_time: int, size: int) -> None:
        if self._run and now - self._run[-1][0] > self.PAUSE_MS:
            self._run.clear()
        self._run.append((now, size))
        while now - self._run[0][0] > self.MEASURE_MS:
            self._run.popleft()
        if self._sent is not None:  # wraps every 64 s; an older packet counts backwards
            self._sent_ms += ((abs_send_time - self._sent + (1 << 23)) % (1 << 24) - (1 << 23)) / 262.144
        self._sent = abs_send_time
        delay = now - self._sent_ms
        while self._delays and self._delays[-1][1] >= delay:
            self._delays.pop()
        self._delays.append((now, delay))
        while now - self._delays[0][0] > self.QUICKEST_MS:
            self._delays.popleft()
        self._queue = delay - self._delays[0][1]
        if self._queue <= self.QUEUE_MS:
            self._queue_at_cut = 0.0

    def add(
        self, arrival_time_ms: int, abs_send_time: int, payload_size: int, ssrc: int
    ) -> tuple[int, list[int]] | None:
        now = arrival_time_ms
        self.inner.add(arrival_time_ms=now, abs_send_time=abs_send_time, payload_size=payload_size, ssrc=ssrc)
        self._measure(now, abs_send_time, payload_size)
        due = self._told is None or now - self._told >= self.INTERVAL_MS
        since_cut = None if self._cut is None else now - self._cut
        if self.overusing():
            carried = self.carried()
            if carried is not None and (since_cut is None or since_cut >= self.INTERVAL_MS):
                lower = max(self.FLOOR, 0.85 * carried)
                if lower < self.estimate:
                    self.estimate, self._cut, due = lower, now, True
                    self._queue_at_cut = self._queue
                    self.cuts += 1
        elif due and (since_cut is None or since_cut >= self.HOLD_MS) and self._queue <= self.QUEUE_MS:
            self.estimate = min(self.CEILING, self.estimate * 1.15)
        if not due:
            return None
        self._told = now
        return int(self.estimate), list(self.inner.ssrcs)


def install_estimator(receiver: Any) -> LanBitrateEstimator | None:
    """Give a video ``RTCRtpReceiver`` our estimate. None (and a warning) when this aiortc is built
    differently; ``tune_answer``'s hints still apply then."""
    name = "_RTCRtpReceiver__remote_bitrate_estimator"
    if getattr(receiver, name, None) is None:
        LOG.warning("This aiortc has no bitrate estimate to replace; mirroring may be slow")
        return None
    estimator = LanBitrateEstimator()
    setattr(receiver, name, estimator)
    return estimator


_RTPMAP_LINE = re.compile(r"^a=rtpmap:(\d+) ([\w-]+)/")


def tune_answer(sdp: str) -> str:
    """Tell the phone's encoder what the TV expects: a home network's bitrate from the first picture
    (libwebrtc's ``x-google-*`` parameters; its default start is 300 kbit/s) and stereo music."""
    wanted = {
        "VP8": f"x-google-start-bitrate={START_BITRATE // 1000};x-google-max-bitrate={MAX_BITRATE // 1000}",
        "OPUS": "stereo=1;maxaveragebitrate=128000;useinbandfec=1",
    }
    wanted["H264"] = wanted["VP8"]
    lines = sdp.splitlines()
    extra = {
        m[1]: wanted[m[2].upper()] for m in map(_RTPMAP_LINE.match, lines) if m and m[2].upper() in wanted
    }
    has_fmtp = {line[7:].split(" ", 1)[0] for line in lines if line.startswith("a=fmtp:")}
    out = []
    for line in lines:
        if line.startswith("a=fmtp:") and (payload := line[7:].split(" ", 1)[0]) in extra:
            line = f"{line};{extra[payload]}"
        out.append(line)
        if (m := _RTPMAP_LINE.match(line)) and m[1] in extra and m[1] not in has_fmtp:
            out.append(f"a=fmtp:{m[1]} {extra[m[1]]}")
    return "\r\n".join(out) + "\r\n"
