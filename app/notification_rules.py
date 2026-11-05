"""Local-time delivery policy, pure and testable; no AI decisions."""
from __future__ import annotations
from datetime import datetime, timedelta


def in_quiet_hours(now: datetime, start: str = '22:00', end: str = '06:00') -> bool:
    """A half-open interval. Handles crossing midnight and 24-hour quiet periods."""
    def minute(value: str) -> int:
        h, m = [int(x) for x in value.split(':')]
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError('INVALID_QUIET_TIME')
        return h * 60 + m
    n, a, b = now.hour * 60 + now.minute, minute(start), minute(end)
    if a == b:
        return False
    return (a <= n < b) if a < b else (n >= a or n < b)


def due_in_window(now: datetime, hour_min: str, late_minutes: int) -> bool:
    h, m = [int(x) for x in hour_min.split(':')]
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return False
    scheduled = now.replace(hour=h, minute=m, second=0, microsecond=0)
    age = now - scheduled
    return timedelta(0) <= age <= timedelta(minutes=late_minutes)


def overlapping(a_start: str | None, a_end: str | None, b_start: str | None, b_end: str | None) -> bool:
    """Only known bounded time ranges, prevents false alarms on all-day events."""
    if not all((a_start, a_end, b_start, b_end)):
        return False
    try:
        from datetime import time
        a, z, b, y = [time.fromisoformat(x) for x in (a_start, a_end, b_start, b_end)]
    except (TypeError, ValueError):
        return False
    return a < y and b < z
