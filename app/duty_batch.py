"""Deterministic, source-grounded multi-date duty import (no LLM, no database).

Only one named person and explicitly enumerated calendar dates are accepted.
Each entry is a one-day event; overnight/repeating shifts require a distinct product flow.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import re
from collections.abc import Iterable

from .duty_safety import (BULK_UNSCOPED, MASS_DELETE, OVERNIGHT, RECURRING,
                          fold, is_duty_text, named_people, text_safety_issue)

DATE = re.compile(r"(?<![\d])(?P<day>0?[1-9]|[12]\d|3[01])[./](?P<month>0?[1-9]|1[0-2])(?:[./](?P<year>\d{4}|\d{2}))?(?!\d)")
TIME_PAIR = re.compile(r"(?<!\d)(?P<start>(?:[01]?\d|2[0-3]):[0-5]\d)\s*[-–—]\s*(?P<end>(?:[01]?\d|2[0-3]):[0-5]\d)(?!\d)")
CLOCK = re.compile(r"(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d(?!\d)")
_MUTATING = re.compile(r"\b(?:добав\w*|запиш\w*|постав\w*|созда\w*|внес\w*|дежурств\w*)\b", re.I)
_READ = re.compile(r"\b(?:какие|когда|покажи|показать|сколько|посмотри|есть\s+ли)\b", re.I)
_DESTRUCTIVE = re.compile(r"\b(?:удал\w*|отмен\w*|очист\w*|замен\w*|перенес\w*|сотр\w*|убер\w*|измени\w*)\b", re.I)


class DutyBatchError(ValueError):
    """Fail closed, with a user-safe clarification."""


@dataclass(frozen=True)
class DutyEntry:
    day: date
    start_time: str | None
    end_time: str | None


@dataclass(frozen=True)
class DutyBatch:
    person: str
    entries: tuple[DutyEntry, ...]
    year_inferred: bool


def looks_like_duty_batch(text: str) -> bool:
    """Only intercept explicit plural create intent, not reads/edits/deletes."""
    clean = fold(text)
    return (is_duty_text(clean) and len(list(DATE.finditer(text))) >= 2
            and bool(_MUTATING.search(clean)) and not _READ.search(clean)
            and not _DESTRUCTIVE.search(clean))


def _resolve(d: str, m: str, year: str | None, today: date) -> tuple[date, bool]:
    day, month = int(d), int(m)
    if year:
        yyyy = int(year)
        if len(year) == 2:
            yyyy += 2000
        try:
            chosen = date(yyyy, month, day)
        except ValueError:
            raise DutyBatchError(f"Невозможная календарная дата: {d}.{m}.{year}") from None
        if chosen < today:
            raise DutyBatchError(f"Дата {chosen.strftime('%d.%m.%Y')} уже прошла. Уточните даты; ничего не сохранено.")
        return chosen, False
    # An omitted year means the next future occurrence; explicit date appears in preview.
    for yyyy in (today.year, today.year + 1):
        try:
            chosen = date(yyyy, month, day)
        except ValueError:
            continue
        if today <= chosen <= today + timedelta(days=366):
            return chosen, True
    raise DutyBatchError(f"Не удалось уточнить год для {d}.{m}. Укажите ДД.ММ.ГГГГ.")


def parse_duty_batch(text: str, people: Iterable[str], *, today: date,
                     limit: int = 40) -> DutyBatch:
    """All-or-nothing parsing for e.g. 'Серёжа дежурства: 26.10.2026 08:00-18:00; 28.10.2026'.

    A trailing interval applies ONLY to the preceding date, never to other dates.
    Mixed timed and untimed shifts are refused to prevent accidental assumptions.
    """
    if not looks_like_duty_batch(text):
        raise DutyBatchError('Напишите «Имя, дежурства» и не менее двух дат ДД.ММ.ГГГГ.')
    clean = fold(text)
    if (MASS_DELETE.search(clean) or BULK_UNSCOPED.search(clean) or
            RECURRING.search(clean) or OVERNIGHT.search(clean)):
        raise DutyBatchError('Повторы, удаление и дежурства через полночь не поддерживаются. Ничего не записано.')
    people_found = named_people(text, people)
    if len(people_found) != 1:
        raise DutyBatchError('Укажите одного человека из семьи для всего списка дежурств. Ничего не записано.')
    person = next(iter(people_found))
    if fold(person) == 'семья':
        raise DutyBatchError('Дежурства нужно привязать к конкретному человеку, не к «Семье».')
    dates = list(DATE.finditer(text))
    if not 2 <= len(dates) <= limit:
        raise DutyBatchError(f'Укажите от 2 до {limit} дат. Ничего не записано.')
    prefix = text[:dates[0].start()]
    if CLOCK.search(prefix):
        raise DutyBatchError('Время перед списком дат неоднозначно. Пишите время после каждой даты.')
    entries = []
    year_inferred = False
    unique: set[date] = set()
    for i, match in enumerate(dates):
        day, inferred = _resolve(match['day'], match['month'], match['year'], today)
        year_inferred |= inferred
        if day in unique:
            raise DutyBatchError(f'Дата {day.strftime("%d.%m.%Y")} повторяется. Ничего не записано.')
        unique.add(day)
        tail = text[match.end():dates[i+1].start() if i+1 < len(dates) else len(text)].strip()
        if i + 1 < len(dates) and re.fullmatch(r'\s*[-–—]\s*', tail):
            raise DutyBatchError('Диапазон дат не равен списку дежурств. Перечислите даты через запятую.')
        pair = TIME_PAIR.search(tail)
        if pair:
            remain = (tail[:pair.start()] + ' ' + tail[pair.end():]).strip(' \n\t,;')
            if remain and not re.fullmatch(r'(?:и|а\s+также)', remain.casefold()):
                raise DutyBatchError(f'Не удалось понять строку для {day.strftime("%d.%m.%Y")}.')
            start, end = pair['start'], pair['end']
            sh, sm = (int(n) for n in start.split(':'))
            eh, em = (int(n) for n in end.split(':'))
            start, end = f'{sh:02d}:{sm:02d}', f'{eh:02d}:{em:02d}'
            if end <= start:
                raise DutyBatchError(f'Дежурство {day.strftime("%d.%m.%Y")} переходит через полночь или имеет неверное время.')
        else:
            if CLOCK.search(tail):
                raise DutyBatchError(f'Для {day.strftime("%d.%m.%Y")} укажите оба времени через тире.')
            if tail.strip(' \n\t,;').casefold() not in ('', 'и', 'а также'):
                raise DutyBatchError(f'Не удалось разобрать интервал возле {day.strftime("%d.%m.%Y")}.')
            start = end = None
        # Reuse the established shift restrictions for each isolated occurrence.
        check_text = 'Дежурство ' + (f'{start}–{end}' if start else '')
        problem = text_safety_issue(check_text, [person])
        if problem:
            raise DutyBatchError(problem)
        entries.append(DutyEntry(day, start, end))
    if len({bool(x.start_time) for x in entries}) > 1:
        raise DutyBatchError('Часть дежурств без времени, часть с временем. Уточните каждый интервал или уберите все времена.')
    return DutyBatch(person, tuple(sorted(entries, key=lambda x: x.day)), year_inferred)
