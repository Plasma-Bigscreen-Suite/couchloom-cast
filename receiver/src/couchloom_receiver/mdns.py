"""mDNS advertisement: ``_couchloom-cast._tcp`` with TXT ``tv_id``, ``name``, ``protocol=1``, ``fp``.

``fp`` is the first 16 characters of the certificate pin, so a phone can tell two TVs with
the same room name apart and notice an identity change before pairing. Never a secret.
"""

from __future__ import annotations

import logging
import re
import socket
from typing import Any

LOG = logging.getLogger(__name__)
SERVICE = "_couchloom-cast._tcp.local."


def txt_record(tv_id: str, name: str, pin: str) -> dict[str, str]:
    return {"tv_id": tv_id, "name": name[:63], "protocol": "1", "fp": pin[:16]}


def instance_name(name: str, tv_id: str) -> str:
    clean = re.sub(r"[^\w \-’']", "", name).strip()[:40] or "Couchloom Cast"
    return f"{clean} ({tv_id[:4]}).{SERVICE}"


def local_addresses() -> list[bytes]:
    out: list[bytes] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))  # no packet is sent; picks the LAN interface
            out.append(socket.inet_aton(probe.getsockname()[0]))
    except OSError:
        pass
    return out


class Advertiser:
    def __init__(self, port: int, zeroconf_factory: Any = None):
        self.port = port
        self._factory = zeroconf_factory
        self._zc: Any = None
        self._info: Any = None

    async def update(self, tv_id: str, name: str, pin: str) -> None:
        from zeroconf import ServiceInfo
        from zeroconf.asyncio import AsyncZeroconf

        info = ServiceInfo(
            SERVICE,
            instance_name(name, tv_id),
            port=self.port,
            properties=txt_record(tv_id, name, pin),
            addresses=local_addresses() or None,
            server=f"couchloom-{tv_id[:8]}.local.",
        )
        if self._zc is None:
            self._zc = (self._factory or AsyncZeroconf)()
        if self._info is not None:
            await self._zc.async_unregister_service(self._info)
        await self._zc.async_register_service(info)
        self._info = info
        LOG.info("Advertising %s on port %d", SERVICE, self.port)

    async def close(self) -> None:
        if self._zc is not None:
            if self._info is not None:
                await self._zc.async_unregister_service(self._info)
            await self._zc.async_close()
            self._zc = None
