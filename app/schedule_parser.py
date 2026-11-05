from __future__ import annotations

import re
from datetime import date, datetime
from typing import Iterable

from .models import BatchExtraction, ImportedRecord

WEEKDAYS = {
    "понедельник": 0,
    "вторник": 1,
    "среда": 2,
    "четверг": 3,
    "пятница": 4,
    "суббота": 5,
    "воскресенье": 6,
}

MONTHS = {
    "января": 1,
    "февраля": 2,
    "марта": 3,
    "апреля": 4,
    "мая": 5,
    "июня": 6,
    "июля": 7,
    "августа": 8,
    "сентября": 9,
    "октября": 10,
    "ноября": 11,
    "декабря": 12,
}

DAY_RE = re.compile(
    r"^(понедельник|вторник|среда|четверг|пятница|суббота|воскресенье)"
    r"(?:\s*[,\-–—]?\s*(\d{1,2})\s+([а-яё]+))?\s*$",
    re.IGNORECASE,
)
TIME_RE = re.compile(
    r"^(\d{1,2}):(\d{2})\s*[-–—]\s*(\d{1,2}):(\d{2})\s+(.+?)\s*$",
    re.IGNORECASE,
)
SAVED_RE = re.compile(r"(?:сохранено\s+)?(\d{1,2})\.(\d{1,2})\.(\d{4})", re.IGNORECASE)
RANGE_RE = re.compile(r"расписание\s+на\s+(\d{1,2})\s+([а-яё]+)\s*[-–—]\s*(\d{1,2})\s+([а-яё]+)", re.IGNORECASE)


def _clean_lines(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r", "\n").split("\n"):
        line = re.sub(r"\s+", " ", raw).strip()
        if line:
            lines.append(line)
    return lines


def _infer_year(lines: Iterable[str], fallback: int) -> int:
    for line in lines:
        m = SAVED_RE.search(line)
        if m:
            return int(m.group(3))
    return fallback


def _person_from_text(instruction: str, source_text: str, people: list[str]) -> str | None:
    haystacks = [instruction.casefold(), source_text.casefold()]
    for person in sorted(people, key=len, reverse=True):
        p = person.casefold().strip()
        if not p:
            continue
        for h in haystacks:
            if re.search(rf"(?<![а-яёa-z0-9]){re.escape(p)}(?![а-яёa-z0-9])", h):
                return person
    return None


def _looks_like_footer(line: str) -> bool:
    folded = line.casefold()
    return (
        folded.startswith("расписание ")
        or "стр. " in folded
        or folded.startswith("сохранено ")
        or folded.startswith("http")
        or folded.startswith("www.")
    )


def _join_title(a: str, b: str) -> str:
    a = re.sub(r"\s+", " ", a).strip(" \t|•·;:")
    b = re.sub(r"\s+", " ", b).strip(" \t|•·;:")
    return (a + " " + b).strip() if b else a


def parse_school_timetable_text(
    text: str,
    *,
    instruction: str = "",
    people: list[str] | None = None,
    now: date | None = None,
) -> BatchExtraction | None:
    """Parse a printed school timetable from an extracted PDF text layer.

    The parser is intentionally conservative. It activates only when there are
    multiple weekday headers and multiple HH:MM-HH:MM lesson rows. Exact dated
    timetable rows become one-off events; weekday-only tables become recurring
    rows. This avoids asking a VLM to reinterpret already-clean PDF text.
    """
    lines = _clean_lines(text)
    if not lines:
        return None

    day_headers = sum(1 for line in lines if DAY_RE.match(line))
    time_rows = sum(1 for line in lines if TIME_RE.match(line))
    school_hint = any(x in (instruction + " " + text).casefold() for x in ("расписан", "урок", "школ"))
    if day_headers < 2 or time_rows < 3 or not school_hint:
        return None

    today = now or date.today()
    year = _infer_year(lines, today.year)
    person = _person_from_text(instruction, text, people or [])

    current_weekday: int | None = None
    current_date: str | None = None
    current_day_count = 0
    records: list[ImportedRecord] = []
    last_record_idx: int | None = None

    for line in lines:
        day_match = DAY_RE.match(line)
        if day_match:
            current_weekday = WEEKDAYS[day_match.group(1).casefold()]
            current_day_count = 0
            last_record_idx = None
            day_no = day_match.group(2)
            month_word = (day_match.group(3) or "").casefold()
            current_date = None
            if day_no and month_word in MONTHS:
                try:
                    current_date = date(year, MONTHS[month_word], int(day_no)).isoformat()
                except ValueError:
                    current_date = None
            continue

        time_match = TIME_RE.match(line)
        if time_match and current_weekday is not None:
            sh, sm, eh, em, title = time_match.groups()
            start_time = f"{int(sh):02d}:{int(sm):02d}"
            end_time = f"{int(eh):02d}:{int(em):02d}"
            current_day_count += 1
            title = _join_title(title, "")
            rec = ImportedRecord(
                kind="event" if current_date else "recurring",
                person=person,
                category="Школа",
                title=title,
                date_expression=current_date,
                weekday=None if current_date else current_weekday,
                sequence_no=current_day_count,
                start_time=start_time,
                end_time=end_time,
                notes="Распознано из школьного расписания",
                confidence=0.99,
                provenance="native_pdf_text",
                source_evidence=f"{line}",
            )
            records.append(rec)
            last_record_idx = len(records) - 1
            continue

        # pypdf frequently wraps long subject names onto the next line.
        if last_record_idx is not None and current_weekday is not None and not _looks_like_footer(line):
            # Do not append obvious preamble/person headings or another schedule title.
            folded = line.casefold()
            if not (
folded.startswith("ученик ")
                or folded.startswith("расписание на ")
                or SAVED_RE.search(line)
            ):
                prev = records[last_record_idx]
                records[last_record_idx] = prev.model_copy(update={"title": _join_title(prev.title, line)})

    if len(records) < 3:
        return None

    exact_dates = sum(bool(r.date_expression) for r in records)
    mode = "на конкретные даты" if exact_dates == len(records) else "как недельный шаблон"
    summary = f"Школьное расписание: {len(records)} уроков, {mode}."
    warnings: list[str] = []
    if person is None:
        warnings.append("Не удалось однозначно определить, кому принадлежит расписание.")
    return BatchExtraction(
        document_type="school_timetable",
        provenance="native_pdf_text",
        inferred_person=person,
        records=records,
        warnings=warnings,
        summary=summary,
    )
