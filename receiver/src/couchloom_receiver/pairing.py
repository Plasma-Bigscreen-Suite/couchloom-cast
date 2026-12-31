"""Pairing offers (T03), pairing requests (T17/P04) and the attempt limits around them.

An offer is a one-use 8-character code plus a one-use QR token, valid ``offer_lifetime``
seconds, withdrawn after 5 wrong codes and replaced by **New code**. Redeeming it creates a
pairing request; nothing is granted until a person chooses **Allow pairing** on the TV, and a
request nobody answers expires (a decline). Only hashes of device tokens are kept.

Confirmation code: on the QR path and in browsers (where the web PKI authenticates the TV) it
is the offer's code. When a code is typed into the native app, it is bound to the certificate
pin the phone saw, so a relay with another certificate shows a different value::

    confirm = 8 chars of HMAC-SHA256(key=code, msg="couchloom-pair-v1|" + pin + "|" + client_nonce),
              byte i -> CODE_ALPHABET[byte % 30], shown as XXXX-XXXX
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any

from couchloom_protocol.constants import CODE_ALPHABET, CODE_LENGTH, format_code, normalize_code

from .util import ApiError, Clock, digest, iso, new_id, same, token

LOG = logging.getLogger(__name__)

MAX_FAILURES = 5
ATTEMPTS_PER_MINUTE = 20
MAX_DEVICES = 32
MAX_PENDING = 8


def bound_confirm_code(code: str, pin: str, client_nonce: str) -> str:
    raw = hmac.new(code.encode(), f"couchloom-pair-v1|{pin}|{client_nonce}".encode(), hashlib.sha256).digest()
    return format_code("".join(CODE_ALPHABET[b % len(CODE_ALPHABET)] for b in raw[:CODE_LENGTH]))


class RateLimiter:
    """At most ``limit`` attempts per ``window`` seconds for each key (an address)."""

    def __init__(self, clock: Clock, limit: int = ATTEMPTS_PER_MINUTE, window: float = 60.0):
        self.clock, self.limit, self.window = clock, limit, window
        self.attempts: dict[str, deque[float]] = defaultdict(deque)

    def hit(self, key: str) -> None:
        now = self.clock.monotonic()
        queue = self.attempts[key]
        while queue and now - queue[0] > self.window:
            queue.popleft()
        if len(queue) >= self.limit:
            error = ApiError("rate_limited", "Too many attempts; wait a minute")
            error.retry_after = int(self.window - (now - queue[0])) + 1
            raise error
        queue.append(now)
        if len(self.attempts) > 4096:
            for stale in [k for k, q in self.attempts.items() if not q or now - q[-1] > self.window]:
                del self.attempts[stale]


@dataclass
class Offer:
    code: str
    token_hash: str
    created: float
    expires: float
    token: str  # kept in memory only, for the owner's QR
    failures: int = 0


@dataclass
class PairingRequest:
    pairing_id: str
    device_name: str
    platform: str
    confirm_code: str
    transport: str  # "native" | "browser"
    created: float
    expires: float
    state: str = "pending"
    device_id: str | None = None
    token: str | None = None  # handed out once, then forgotten
    delivered: bool = False
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    def public(self) -> dict[str, Any]:
        return {
            "pairing_id": self.pairing_id,
            "device_name": self.device_name,
            "platform": self.platform,
            "confirm_code": self.confirm_code,
            "created_at": iso(self.created),
            "expires_at": iso(self.expires),
        }


class Pairing:
    def __init__(self, clock: Clock, offer_lifetime: float = 300.0, request_lifetime: float = 120.0):
        self.clock = clock
        self.offer_lifetime = offer_lifetime
        self.request_lifetime = request_lifetime
        self.offer: Offer | None = None
        self.requests: dict[str, PairingRequest] = {}
        self.limiter = RateLimiter(clock)

    # -- offers -------------------------------------------------------------------------------------

    def new_offer(self) -> Offer:
        """**New code** on T03: the previous offer stops working at once."""
        now = self.clock.time()
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        offer_token = token(24)
        self.offer = Offer(code, digest(offer_token), now, now + self.offer_lifetime, offer_token)
        LOG.info("Pairing offer issued, valid %d s", int(self.offer_lifetime))
        return self.offer

    def withdraw(self) -> None:
        self.offer = None

    def current_offer(self) -> Offer | None:
        if self.offer is not None and self.clock.time() >= self.offer.expires:
            LOG.info("Pairing offer expired")
            self.offer = None
        return self.offer

    def redeem(self, *, address: str, code: str | None, offer: str | None) -> Offer:
        """Check a code or QR token; a correct one ends the offer (one use)."""
        self.limiter.hit(address)
        current = self.current_offer()
        if current is None:
            raise ApiError("expired", "No pairing code is shown on the TV; choose Pair a phone")
        if offer is not None:
            ok = same(digest(offer), current.token_hash)
        else:
            wanted = normalize_code(code)
            ok = wanted is not None and same(wanted, current.code)
        if not ok:
            current.failures += 1
            if current.failures >= MAX_FAILURES:
                LOG.warning("Pairing offer withdrawn after %d wrong attempts", current.failures)
                self.offer = None
                raise ApiError("expired", "Too many wrong codes; choose New code on the TV")
            raise ApiError("forbidden", "That code does not match the TV")
        self.offer = None
        return current

    # -- requests -----------------------------------------------------------------------------------

    def create_request(
        self, *, device_name: str, platform: str, confirm_code: str, transport: str
    ) -> PairingRequest:
        self.sweep()
        if len([r for r in self.requests.values() if r.state == "pending"]) >= MAX_PENDING:
            raise ApiError("rate_limited", "Too many pairing requests are waiting")
        now = self.clock.time()
        request = PairingRequest(
            pairing_id=new_id("p-"),
            device_name=device_name,
            platform=platform,
            confirm_code=confirm_code,
            transport=transport,
            created=now,
            expires=now + self.request_lifetime,
        )
        self.requests[request.pairing_id] = request
        return request

    def get(self, pairing_id: str) -> PairingRequest:
        self.sweep()
        request = self.requests.get(pairing_id)
        if request is None:
            raise ApiError("not_found", "Unknown pairing request")
        return request

    def pending(self) -> list[PairingRequest]:
        self.sweep()
        return [r for r in self.requests.values() if r.state == "pending"]

    def finish(self, request: PairingRequest, state: str) -> bool:
        """Move a pending request to a final state exactly once."""
        if request.state != "pending":
            return False
        request.state = state
        request.changed.set()
        return True

    def sweep(self) -> list[PairingRequest]:
        """Expire unanswered requests (a decline) and forget old ones."""
        now = self.clock.time()
        expired = []
        for request in list(self.requests.values()):
            if request.state == "pending" and now >= request.expires:
                self.finish(request, "expired")
                expired.append(request)
            elif request.state != "pending" and now >= request.expires + 600:
                del self.requests[request.pairing_id]
        return expired
