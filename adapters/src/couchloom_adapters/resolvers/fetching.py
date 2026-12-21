"""Calling the receiver's ``SafeFetcher`` for the first bytes of a resource."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any

from couchloom_protocol.ports import FetchResult


def supports_truncate(fetcher: Any) -> bool:
    try:
        return "truncate" in inspect.signature(fetcher.fetch).parameters
    except (TypeError, ValueError):
        return False


async def fetch_head(
    fetcher: Any, url: str, *, max_bytes: int = 262144, headers: Mapping[str, str] | None = None
) -> FetchResult:
    """GET the start of ``url``: a Range request, and with a fetcher that can cut a long body
    (the requested ``truncate`` port addition), the first ``max_bytes`` of a server that ignores
    Range. A fetcher without it refuses such a body as ``too_large``."""
    send = {"Range": f"bytes=0-{max_bytes - 1}", **(headers or {})}
    if supports_truncate(fetcher):
        return await fetcher.fetch(url, max_bytes=max_bytes, headers=send, truncate=True)
    return await fetcher.fetch(url, max_bytes=max_bytes, headers=send)
