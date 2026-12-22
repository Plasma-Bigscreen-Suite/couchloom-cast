"""Guest invites (T04) and the short-lived browser sessions they create (P16, P24).

An invite is for this TV only, lasts ``guest_minutes`` (default 2 hours), can be extended by
30 minutes and ended. Ending it, or its expiry, closes every guest session and rotates the
invite: the old QR never works again. Idle guest sessions close on their own. The invite
token is kept in memory only (the store holds its hash); after a restart a fresh token is
issued for the same invite, so the TV shows a new QR and joined guests stay.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from .db import Store
from .util import ApiError, Clock, digest, iso, new_id, same, token

LOG = logging.getLogger(__name__)
MAX_GUESTS = 16


@dataclass
class Invite:
    token: str
    token_hash: str
    created: float
    expires: float
    generation: int


class Guests:
    def __init__(
        self, store: Store, clock: Clock, *, minutes: float, extend_minutes: float, idle_minutes: float
    ):
        self.store, self.clock = store, clock
        self.minutes, self.extend_minutes, self.idle_minutes = minutes, extend_minutes, idle_minutes
        self.invite: Invite | None = None
        saved = store.get("guest_invite")
        if saved and saved.get("expires", 0) > clock.time():
            self._issue(saved["created"], saved["expires"], saved["generation"])
        else:
            store.put("guest_invite", None)
            for guest in store.guests():
                store.delete_guest(guest["guest_id"])

    def _issue(self, created: float, expires: float, generation: int) -> Invite:
        secret = token(24)
        self.invite = Invite(secret, digest(secret), created, expires, generation)
        self.store.put(
            "guest_invite",
            {
                "token_hash": self.invite.token_hash,
                "created": created,
                "expires": expires,
                "generation": generation,
            },
        )
        return self.invite

    def _generation(self) -> int:
        saved = self.store.get("guest_invite") or {}
        return max(int(saved.get("generation", 0)), int(self.store.get("guest_invite_generation", 0))) + 1

    # -- the TV's actions ---------------------------------------------------------------------------

    def open(self) -> Invite:
        """Guest access on T04: show the current invite, or start a new one."""
        current = self.current()
        if current is not None:
            return current
        now = self.clock.time()
        LOG.info("Guest invite opened for %d min", int(self.minutes))
        return self._issue(now, now + self.minutes * 60, self._generation())

    def extend(self) -> Invite:
        current = self.current()
        if current is None:
            raise ApiError("not_found", "Guest access is not open")
        current.expires += self.extend_minutes * 60
        self.store.put(
            "guest_invite",
            {
                "token_hash": current.token_hash,
                "created": current.created,
                "expires": current.expires,
                "generation": current.generation,
            },
        )
        for guest in self.store.guests():
            guest["expires"] = current.expires
            self.store.save_guest(guest)
        return current

    def end(self) -> list[dict[str, Any]]:
        """End access: returns the guest sessions that were closed."""
        closed = self.store.guests()
        for guest in closed:
            self.store.delete_guest(guest["guest_id"])
        if self.invite is not None:
            LOG.info("Guest invite ended; %d guest session(s) closed", len(closed))
        saved = self.store.get("guest_invite") or {}
        self.invite = None
        # keep the generation so a new invite never reuses an old number
        self.store.put("guest_invite_generation", int(saved.get("generation", 0)))
        self.store.put("guest_invite", None)
        return closed

    def current(self) -> Invite | None:
        if self.invite is not None and self.clock.time() >= self.invite.expires:
            return None
        return self.invite

    def expired(self) -> bool:
        return self.invite is not None and self.clock.time() >= self.invite.expires

    # -- guests -------------------------------------------------------------------------------------

    def join(self, invite_token: str, name: str) -> tuple[dict[str, Any], str]:
        current = self.current()
        if current is None or not same(digest(invite_token), current.token_hash):
            raise ApiError("expired", "This invite has ended; ask for a new QR code on the TV")
        if len(self.store.guests()) >= MAX_GUESTS:
            raise ApiError("rate_limited", "Too many guests are connected")
        now = self.clock.time()
        secret = token(32)
        guest = {
            "guest_id": new_id("g-"),
            "name": name.strip()[:64],
            "joined": now,
            "expires": current.expires,
            "last_seen": now,
            "generation": current.generation,
            "private_session": False,
        }
        self.store.save_guest(guest, digest(secret))
        return guest, secret

    def authenticate(self, secret: str) -> dict[str, Any] | None:
        guest = self.store.guest_by_hash(digest(secret))
        if guest is None:
            return None
        now = self.clock.time()
        current = self.current()
        if (
            current is None
            or guest["generation"] != current.generation
            or now >= guest["expires"]
            or now - guest["last_seen"] > self.idle_minutes * 60
        ):
            return None
        if now - guest["last_seen"] > 15:
            guest["last_seen"] = now
            self.store.save_guest(guest)
        return guest

    def idle(self) -> list[dict[str, Any]]:
        """Guest sessions idle for too long (closed by the caller)."""
        now = self.clock.time()
        return [g for g in self.store.guests() if now - g["last_seen"] > self.idle_minutes * 60]

    def remove(self, guest_id: str) -> None:
        self.store.delete_guest(guest_id)

    def sessions(self) -> list[dict[str, Any]]:
        return [
            {
                "guest_id": g["guest_id"],
                "name": g["name"],
                "joined_at": iso(g["joined"]),
                "expires_at": iso(g["expires"]),
            }
            for g in self.store.guests()
        ]

    def public(self, origin: str | None) -> dict[str, Any] | None:
        current = self.current()
        if current is None:
            return None
        url = f"{origin}/g#i={current.token}" if origin else None
        return {
            "url": url,
            "expires_at": iso(current.expires),
            "created_at": iso(current.created),
            "sessions": len(self.store.guests()),
        }
