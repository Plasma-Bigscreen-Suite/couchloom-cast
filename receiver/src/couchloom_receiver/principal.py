"""Who is asking, and what they may do. Every route checks these on the receiver."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from couchloom_protocol.constants import DEFAULT_PERMISSIONS

from .util import ApiError, first_name

NO_PERMISSIONS = {
    "interrupt": "block",
    "wake": False,
    "remote": False,
    "private_albums": False,
    "history": False,
}


@dataclass
class Principal:
    role: str  # owner | device | guest
    id: str | None
    name: str | None
    permissions: dict[str, Any] = field(default_factory=dict)
    private_session: bool = False
    device_name: str | None = None
    platform: str | None = None
    transport: str = "ui"  # ui | native | browser
    token_hash: str | None = None
    expires: float | None = None
    publisher: bool = False  # Home Assistant and similar: a redacted, id-free view

    @property
    def key(self) -> str:
        return f"{self.role}:{self.id}"

    @property
    def is_owner(self) -> bool:
        return self.role == "owner"

    def perm(self, name: str) -> Any:
        if self.is_owner:
            return "play_now" if name == "interrupt" else True
        return self.permissions.get(name, NO_PERMISSIONS[name])

    def require(self, name: str, message: str) -> None:
        if not self.perm(name):
            raise ApiError("forbidden", message)

    def require_role(self, *roles: str) -> None:
        if self.role not in roles:
            if self.role == "guest":
                raise ApiError("forbidden", "Guests cannot do that")
            raise ApiError("forbidden", "Not allowed")

    def sender(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "name": self.name, "role": self.role}
        if self.device_name:
            out["device"] = self.device_name
        return out

    def sender_for(self, viewer: Principal) -> dict[str, Any]:
        """How this sender appears to ``viewer`` (guests see first names only)."""
        if viewer.is_owner:
            return self.sender()
        if self.role == "integration":
            return {"id": None, "name": self.name, "role": self.role}
        return {"id": None, "name": first_name(self.name), "role": self.role}


def owner(name: str | None = None) -> Principal:
    return Principal("owner", "local", name, {}, transport="ui")


def publisher() -> Principal:
    return Principal("device", None, "publisher", dict(NO_PERMISSIONS), publisher=True)


INTEGRATIONS = {"home_assistant": "Home Assistant"}


def integration(source: str) -> Principal:
    """A local integration sending on the owner's behalf (``integration.submit``). Its own plugin
    has already applied the owner's choices for it (T13); here it may play now, ask or queue, and
    nothing else: no wake, no remote, no private albums, no history, never a private session."""
    permissions = dict(NO_PERMISSIONS, interrupt="play_now")
    return Principal("integration", source, INTEGRATIONS[source], permissions, transport="ui")


def device_permissions(stored: dict[str, Any] | None) -> dict[str, Any]:
    out = dict(DEFAULT_PERMISSIONS)
    for key, value in (stored or {}).items():
        if key in out:
            out[key] = value
    return out


def allowed_actions(principal: Principal, guest_decision: str) -> list[str]:
    """The actions this sender may request (P08 labels): Play now, Ask on TV, Add to queue."""
    if principal.is_owner:
        return ["play_now", "queue"]
    rule = guest_decision if principal.role == "guest" else principal.perm("interrupt")
    return {
        "play_now": ["play_now", "queue"],
        "ask": ["ask", "queue"],
        "queue_only": ["queue"],
    }.get(rule, [])
