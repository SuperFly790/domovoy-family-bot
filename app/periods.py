from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Iterable
from zoneinfo import ZoneInfo

from .config import get_settings
from .domain import resolve_date_expression


MONTHS_RU = {
    "января": 1, "январь": 1,
    "февраля": 2, "февраль": 2,
    "марта": 3, "март": 3,
    "апреля": 4, "апрель": 4,
    "мая": 5, "май": 5,
    "июня": 6, "июнь": 6,
    "июля": 7, "июль": 7,
    "августа": 8, "август": 8,
    "сентября": 9, "сентябрь": 9,
    "октября": 10, "октябрь": 10,
    "ноября": 11, "ноябрь": 11,
    "декабря": 12, "декабрь": 12,
}


def _reference_dt(reference: date | datetime | None = None) -> datetime:
    if isinstance(reference, datetime):
        return reference
    tz = ZoneInfo(get_settings().family_timezone)
    if isinstance(reference, date):
        return datetime(reference.year, reference.month, reference.day, 12, 0, tzinfo=tz)
    return datetime.now(tz)


def _parse_day_month(day: int, month: int, year: int | None, reference: datetime) -> date | None:
    try:
        if year is None:
            year = reference.year
            candidate = date(year, month, day)
            # Calendar input without a year is normally future-facing.
            if candidate < reference.date() - timedelta(days=1):
                candidate = date(year + 1, month, day)
            return candidate
        if year < 100:
            year += 2000
        return date(year, month, day)
    except ValueError:
        return None


def parse_period_range(text: str, reference: date | datetime | None = None) -> tuple[str, str] | None:
    """Parse common Russian bounded-period phrases deterministically.

    Supported examples:
      с 12 по 25 октября
      с 12 октября по 25 октября 2026
      12.10.2026 - 25.10.2026
      две недели с 3 ноября
      14 дней с 3 ноября
    """
    raw = " ".join(str(text).strip().split())
    clean = raw.casefold()
    ref = _reference_dt(reference)

    # Numeric range: 12.10.2026 - 25.10.2026
    m = re.search(
        r"(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\s*[-–—]\s*"
        r"(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?",
        clean,
    )
    if m:
        d1, mo1, y1, d2, mo2, y2 = m.groups()
        start = _parse_day_month(int(d1), int(mo1), int(y1) if y1 else None, ref)
        end = _parse_day_month(int(d2), int(mo2), int(y2) if y2 else (start.year if start else None), ref)
        if start and end and end >= start:
            return start.isoformat(), end.isoformat()

    month_alt = "|".join(sorted(MONTHS_RU, key=len, reverse=True))

    # "с 12 по 25 октября [2026]"
    m = re.search(
        rf"\bс\s+(\d{{1,2}})\s+по\s+(\d{{1,2}})\s+({month_alt})(?:\s+(\d{{4}}))?",
        clean,
    )
    if m:
        d1, d2, month_word, year = m.groups()
        start = _parse_day_month(int(d1), MONTHS_RU[month_word], int(year) if year else None, ref)
        end = _parse_day_month(int(d2), MONTHS_RU[month_word], start.year if start else (int(year) if year else None), ref)
        if start and end and end >= start:
            return start.isoformat(), end.isoformat()

    # "с 12 октября [2026] по 25 октября [2026]"
    m = re.search(
        rf"\bс\s+(\d{{1,2}})\s+({month_alt})(?:\s+(\d{{4}}))?"
        rf"\s+по\s+(\d{{1,2}})\s+({month_alt})(?:\s+(\d{{4}}))?",
        clean,
    )
    if m:
        d1, mw1, y1, d2, mw2, y2 = m.groups()
        start = _parse_day_month(int(d1), MONTHS_RU[mw1], int(y1) if y1 else None, ref)
        end_year = int(y2) if y2 else (start.year if start else None)
        end = _parse_day_month(int(d2), MONTHS_RU[mw2], end_year, ref)
        if start and end and end < start and not y2:
            end = _parse_day_month(int(d2), MONTHS_RU[mw2], (start.year + 1) if start else None, ref)
        if start and end and end >= start:
            return start.isoformat(), end.isoformat()

    # Duration: "две недели с 3 ноября", "14 дней с 3 ноября"
    duration_days = None
    dm = re.search(r"\b(одн(?:а|у)|1|две|2|три|3)\s+недел", clean)
    if dm:
        token = dm.group(1)
        weeks = {"одна": 1, "одну": 1, "1": 1, "две": 2, "2": 2, "три": 3, "3": 3}.get(token)
        if weeks:
            duration_days = weeks * 7
    if duration_days is None:
        dm = re.search(r"\b(\d{1,3})\s+дн", clean)
        if dm:
            duration_days = int(dm.group(1))

    if duration_days:
        sm = re.search(r"\bс\s+(.+)$", raw, flags=re.IGNORECASE)
        if sm:
            start_iso = resolve_date_expression(sm.group(1), reference=ref)
            if start_iso:
                start = date.fromisoformat(start_iso)
                end = start + timedelta(days=duration_days - 1)
                return start.isoformat(), end.isoformat()

    # Generic "с X по Y" fallback. Useful when both sides are individually
    # understood by dateparser.
    m = re.search(r"\bс\s+(.+?)\s+по\s+(.+)$", raw, flags=re.IGNORECASE)
    if m:
        start_iso = resolve_date_expression(m.group(1), reference=ref)
        end_iso = resolve_date_expression(m.group(2), reference=ref)
        if start_iso and end_iso and end_iso >= start_iso:
            return start_iso, end_iso

    return None


def inclusive_days(start_iso: str, end_iso: str) -> int:
    return (date.fromisoformat(end_iso) - date.fromisoformat(start_iso)).days + 1


def period_progress(target: date, start_iso: str, end_iso: str) -> tuple[int, int]:
    start = date.fromisoformat(start_iso)
    end = date.fromisoformat(end_iso)
    total = (end - start).days + 1
    current = (target - start).days + 1
    return max(1, current), max(1, total)
