"""Time on the TV: the one place where wire seconds become QML milliseconds and back.

Every position and duration on the wire and in Python is in seconds (float). Qt Quick's
PlayerOverlay and SeekBar work in milliseconds. `seconds_to_ms` is called once, in the model
layer, for values going to QML; `ms_to_seconds` once for a seek coming back from QML.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta


def seconds_to_ms(seconds: float | None) -> float:
    """Wire seconds to QML milliseconds. Unknown (None, NaN, negative) is 0."""
    if seconds is None:
        return 0.0
    value = float(seconds)
    if math.isnan(value) or math.isinf(value) or value < 0:
        return 0.0
    return value * 1000.0


def ms_to_seconds(ms: float | None) -> float:
    """QML milliseconds to wire seconds, never negative."""
    if ms is None:
        return 0.0
    value = float(ms)
    if math.isnan(value) or math.isinf(value) or value < 0:
        return 0.0
    return value / 1000.0


def parse_instant(text: str | None) -> datetime | None:
    """An ISO 8601 instant; a value without an offset is taken as UTC."""
    if not text:
        return None
    try:
        value = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value


def interpolate_position(
    position: float | None,
    position_at: str | None,
    rate: float | None,
    now: datetime,
    duration: float | None = None,
) -> float | None:
    """The position now, from the last reported one (positions are not streamed)."""
    if position is None:
        return None
    at = parse_instant(position_at)
    value = float(position)
    if at is not None and rate:
        value += max(0.0, (now - at).total_seconds()) * float(rate)
    if duration is not None and duration > 0:
        value = min(value, float(duration))
    return max(0.0, value)


def clock_text(moment: datetime) -> str:
    """'8:42 PM' style, as in the pictures (12-hour, no leading zero)."""
    hour = moment.hour % 12 or 12
    return f"{hour}:{moment.minute:02d} {'AM' if moment.hour < 12 else 'PM'}"


def duration_text(seconds: float | None) -> str:
    """'3:47', '45:07', '1:02:03'. Unknown is ''."""
    if seconds is None:
        return ""
    total = max(0, round(float(seconds)))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def countdown_text(until: datetime | None, now: datetime) -> str:
    """Minutes and seconds left, never negative."""
    if until is None:
        return ""
    left = max(timedelta(0), until - now)
    return duration_text(left.total_seconds())
