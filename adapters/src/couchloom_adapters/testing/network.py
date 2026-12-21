"""A fake Internet on loopback for tests: public-looking names and addresses that really dial
local test servers, plus hosts that resolve to private addresses or rebind between lookups.

``TestNetwork.lookup`` answers from a table (host → addresses); ``target`` maps a *checked*
public test address to the local socket that serves it. Addresses are from the documentation
ranges' public neighbours (``198.51.100.0/24`` is TEST-NET-2 and therefore not global, so the
table uses ``93.184.x`` style addresses that ``ipaddress`` treats as global).
"""

from __future__ import annotations

from collections import defaultdict

from couchloom_media.netguard import Network, Policy


class TestNetwork(Network):
    __test__ = False

    def __init__(self) -> None:
        self.hosts: dict[str, list[list[str]]] = {}
        self.ports: dict[str, tuple[str, int]] = {}
        self.lookups: defaultdict[str, int] = defaultdict(int)
        self._next = 10

    def serve(self, host: str, port: int) -> str:
        """``host`` resolves to a new public test address that dials ``127.0.0.1:port``."""
        address = f"93.184.216.{self._next}"
        self._next += 1
        self.hosts[host] = [[address]]
        self.ports[address] = ("127.0.0.1", port)
        return address

    def answer(self, host: str, *answers: list[str]) -> None:
        """Successive lookups get successive answers (the last one repeats): rebinding."""
        self.hosts[host] = [list(a) for a in answers]

    async def lookup(self, host: str, port: int) -> list[str]:
        answers = self.hosts.get(host)
        if not answers:
            raise OSError(f"unknown test host {host}")
        n = self.lookups[host]
        self.lookups[host] += 1
        return answers[min(n, len(answers) - 1)]

    def target(self, address: str, port: int) -> tuple[str, int]:
        if address in self.ports:
            return self.ports[address]
        # A checked address that is not one of ours: never dial out of the test.
        return "127.0.0.1", 9


def policy_for(network: TestNetwork) -> Policy:
    return Policy(network=network, lookup_timeout=2.0)
