"""Strict, small validation helpers for the Telegram inline time picker."""
from __future__ import annotations

import re

_CLOCK = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def normalize_time_choice(value: str | None) -> str | None:
    if value in (None, ""):
        return None
    raw = str(value).strip().replace(".", ":")
    if re.fullmatch(r"\d{1,2}:\d{2}", raw):
        h, m = map(int, raw.split(":"))
        raw = f"{h:02d}:{m:02d}"
    if not _CLOCK.fullmatch(raw):
        raise ValueError("Неверное значение времени в календаре")
    return raw


def validate_time_choice(start: str | None, end: str | None) -> str | None:
    if (start is not None and not _CLOCK.fullmatch(start)) or (end is not None and not _CLOCK.fullmatch(end)):
        return "Некорректные часы или минуты"
    if start is None and end is not None:
        return "Сначала укажите время начала"
    if start is not None and end is not None and end <= start:
        return "Окончание должно быть позже начала. Для перехода через полночь нужна отдельная запись."
    return None


def describe_time_choice(start: str | None, end: str | None) -> str:
    return f"Начало: {start or '—'}\nОкончание: {end or '—'}"
