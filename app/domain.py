from __future__ import annotations

import hashlib
import json
import re
from calendar import monthrange
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import dateparser

from .categories import category_key_for_value, normalize_category
from .duty_safety import proposal_issue, is_duty_text
from .config import get_settings
from .db import connection, insert_audit_tx, person_id
from .replace_scope import replacement_window, template_occurrences
from .models import (
    BatchExtraction,
    BatchProposalPayload,
    BatchSourceType,
    ExtractedIntent,
    ImportedRecord,
    IntentType,
    ProposalPayload,
)

RUS_WEEKDAYS = {
    "понедельник": 0,
    "вторник": 1,
    "среда": 2,
    "среду": 2,
    "четверг": 3,
    "пятница": 4,
    "пятницу": 4,
    "суббота": 5,
    "субботу": 5,
    "воскресенье": 6,
}


def resolve_date_expression(expr: str | None, reference: datetime | None = None) -> str | None:
    if not expr:
        return None
    settings = get_settings()
    reference = reference or datetime.now(ZoneInfo(settings.family_timezone))
    clean = expr.strip().casefold().strip(" .,!?:;")

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", clean):
        try:
            return date.fromisoformat(clean).isoformat()
        except ValueError:
            return None

    direct = {"сегодня": 0, "завтра": 1, "послезавтра": 2, "вчера": -1, "позавчера": -2}
    if clean in direct:
        return (reference.date() + timedelta(days=direct[clean])).isoformat()

    if "конц" in clean and "недел" in clean:
        return (reference.date() + timedelta(days=6 - reference.weekday())).isoformat()
    if "конц" in clean and "месяц" in clean:
        last = monthrange(reference.year, reference.month)[1]
        return date(reference.year, reference.month, last).isoformat()

    for word, weekday in RUS_WEEKDAYS.items():
        if word in clean:
            if "следующ" in clean:
                # Product rule PD02: nearest strictly future occurrence.
                delta = (weekday - reference.weekday()) % 7 or 7
            else:
                delta = (weekday - reference.weekday()) % 7
                if delta == 0 and "сегодня" not in clean:
                    delta = 7
            return (reference.date() + timedelta(days=delta)).isoformat()

    parsed = dateparser.parse(
        expr,
        languages=["ru"],
        settings={
            "RELATIVE_BASE": reference.replace(tzinfo=None),
            "PREFER_DATES_FROM": "future",
            "DATE_ORDER": "DMY",
            "RETURN_AS_TIMEZONE_AWARE": False,
        },
    )
    return parsed.date().isoformat() if parsed else None


def validate_time(value: str | None) -> bool:
    return value is None or bool(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value))


def _assert_valid_interval(start: str | None, end: str | None) -> None:
    if start and end and start >= end:
        raise ValueError('Время окончания должно быть позже времени начала')


def _weekdays(intent: ExtractedIntent) -> list[int]:
    days = list(intent.weekdays)
    if intent.weekday is not None and intent.weekday not in days:
        days.append(intent.weekday)
    return sorted(set(days))



_DATE_WORDS = {
    "сегодня","завтра","послезавтра","вчера","позавчера",
    "понедельник","понедельника","вторник","вторника","среда","среду","среды",
    "четверг","четверга","пятница","пятницу","пятницы","суббота","субботу",
    "воскресенье","воскресенья",
}


def _ru_stem_token(token: str) -> str:
    token = re.sub(r"[^a-zа-яё0-9]+", "", token.casefold())
    if len(token) <= 4:
        return token
    endings = (
        "ого","ему","ому","ими","ыми","его","ая","яя","ое","ее","ый","ий","ой",
        "ую","юю","ам","ям","ах","ях","ом","ем","ов","ев","ей","ы","и","а","я","у","ю","е",
    )
    for ending in endings:
        if token.endswith(ending) and len(token) - len(ending) >= 4:
            return token[:-len(ending)]
    return token


def _reference_stems(text: str | None) -> set[str]:
    if not text:
        return set()
    words = re.findall(r"[a-zа-яё0-9]+", text.casefold())
    return {
        _ru_stem_token(w) for w in words
        if w not in _DATE_WORDS and w not in {"в","во","на","к","ко","урок","занятие","занятия"}
    }


def _title_matches_reference(title: str, reference: str | None) -> bool:
    wanted = _reference_stems(reference)
    if not wanted:
        return False
    have = {_ru_stem_token(w) for w in re.findall(r"[a-zа-яё0-9]+", title.casefold())}
    return all(any(h.startswith(w) or w.startswith(h) for h in have) for w in wanted)


async def _resolve_edit_target(intent: ExtractedIntent, resolved_date: str | None) -> tuple[str | None, int | None, str | None, list[str]]:
    if not intent.person or not resolved_date or not intent.original_reference:
        return None, None, None, []
    pid = await person_id(intent.person)
    if not pid:
        return None, None, None, []
    target = date.fromisoformat(resolved_date)
    candidates: list[tuple[str,int,str,str | None]] = []

    async with connection() as db:
        erows = await (
            await db.execute(
                """
                SELECT id,title,category,category_key,start_time FROM events
                WHERE person_id=? AND status='active' AND deleted_at IS NULL
                  AND event_date<=? AND COALESCE(end_date,event_date)>=?
                """,
                (pid, resolved_date, resolved_date),
            )
        ).fetchall()
        for r in erows:
            if _title_matches_reference(str(r["title"]), intent.original_reference) or (
                category_key_for_value(intent.original_reference) != 'other' and
                category_key_for_value(intent.original_reference) ==
                category_key_for_value(r["category_key"] or r["category"])
            ):
                candidates.append(("event", int(r["id"]), str(r["title"]), r["start_time"]))

        trows = await (
            await db.execute(
                """
                SELECT id,title,category,category_key,start_time,valid_from,valid_until
                FROM schedule_templates
                WHERE person_id=? AND active=1 AND weekday=?
                  AND (valid_from IS NULL OR valid_from<=?)
                  AND (valid_until IS NULL OR valid_until>=?)
                  AND (COALESCE(week_parity,'all')='all' OR week_parity=?)
                """,
                (pid, target.weekday(), resolved_date, resolved_date,
                 'even' if target.isocalendar().week % 2 == 0 else 'odd'),
            )
        ).fetchall()
        for r in trows:
            if _title_matches_reference(str(r["title"]), intent.original_reference) or (
                category_key_for_value(intent.original_reference) != 'other' and
                category_key_for_value(intent.original_reference) ==
                category_key_for_value(r["category_key"] or r["category"])
            ):
                override = await (
                    await db.execute(
                        "SELECT action FROM overrides WHERE template_id=? AND original_date=?",
                        (r["id"], resolved_date),
                    )
                ).fetchone()
                if override and override["action"] in {"cancel", "move"}:
                    continue
                candidates.append(("template", int(r["id"]), str(r["title"]), r["start_time"]))

    # A moved-in occurrence needs original_date identity. The v0.8.8 payload
    # has no such field: fail closed rather than target an unrelated template.
    if not candidates:
        async with connection() as db:
            moved = await (await db.execute(
                """SELECT 1 FROM overrides o JOIN schedule_templates t ON t.id=o.template_id
                   WHERE t.person_id=? AND t.active=1 AND o.action='move'
                     AND o.new_date=? LIMIT 1""", (pid, resolved_date)
            )).fetchone()
        if moved:
            return None, None, None, [
                "Есть перенесённое занятие на эту дату. Пока отмените его через ручное меню расписания; "
                "текстовая отмена переноса требует точной исходной даты."
            ]

    # If a new start time was explicitly supplied, it is a desired new value, not a target selector.
    if len(candidates) == 1:
        typ, ident, title, start = candidates[0]
        summary = f"{title}" + (f" · {start}" if start else "")
        return typ, ident, summary, []
    if not candidates:
        return None, None, None, ["Не найдено существующее занятие, подходящее под описание"]
    labels = [f"{c[2]}{(' · ' + c[3]) if c[3] else ''}" for c in candidates[:5]]
    return None, None, None, ["Найдено несколько подходящих занятий: " + "; ".join(labels)]

async def _mutation_target_snapshot(target_type: str, target_id: int,
                                    target_date: str, *, db=None) -> dict[str, Any] | None:
    """Snapshot a target's calendar facts; never infer time from an LLM value."""
    async def read(conn):
        if target_type == 'event':
            row = await (await conn.execute(
                "SELECT id,title,event_date,start_time,end_time,updated_at,status FROM events WHERE id=? AND deleted_at IS NULL",
                (target_id,))).fetchone()
            return dict(row) if row else None
        row = await (await conn.execute(
            "SELECT id,title,weekday,start_time,end_time,updated_at,active FROM schedule_templates WHERE id=?",
            (target_id,))).fetchone()
        if not row:
            return None
        record = dict(row)
        override = await (await conn.execute(
            'SELECT action,new_date,new_start_time,new_end_time,source FROM overrides WHERE template_id=? AND original_date=?',
            (target_id,target_date))).fetchone()
        record['override'] = dict(override) if override else None
        return record
    if db is not None:
        return await read(db)
    async with connection() as conn:
        return await read(conn)


def _effective_target_clocks(target: dict[str, Any]) -> tuple[str | None, str | None]:
    """Use the visible occurrence clock, not the unmodified weekly template.

    For 'modify', NULL means inherit and '' means explicitly no clock.
    Moved/cancelled occurrences are refused by the proposal validation gate.
    """
    start, end = target.get('start_time'), target.get('end_time')
    override = target.get('override') or {}
    if override.get('action') == 'modify':
        if override.get('new_start_time') is not None:
            start = override['new_start_time'] or None
        if override.get('new_end_time') is not None:
            end = override['new_end_time'] or None
    return start, end


def _shifted_clock(start: str, shift: int) -> str:
    hours, minutes = map(int,start.split(':'))
    next_minutes = hours*60 + minutes + shift
    if not 0 <= next_minutes < 24*60:
        raise ValueError('Перенос выходит за границы суток; уточните дату')
    return f'{next_minutes//60:02d}:{next_minutes%60:02d}'


def _end_preserving_duration(old_start: str, old_end: str, new_start: str) -> str:
    oh,om = map(int,old_start.split(':'))
    eh,em = map(int,old_end.split(':'))
    nh,nm = map(int,new_start.split(':'))
    duration = (eh*60+em)-(oh*60+om)
    if duration <= 0:
        raise ValueError('Неизвестна положительная длительность исходного занятия')
    end = nh*60+nm+duration
    if end >= 24*60:
        raise ValueError('Новое окончание выходит за границы суток; уточните дату и время')
    return f'{end//60:02d}:{end%60:02d}'


def relative_shift_minutes(text: str | None) -> int | None:
    """Recognize a user's *relative* request without trusting LLM clock fields.

    Unknown language is left to clarification, not converted to a guess.
    """
    s = ' '.join((text or '').casefold().split())
    m = re.search(r'\bна\s+(полчаса|полчасика|час|один\s+час|\d{1,3}\s*(?:минут\w*|час\w*))\s+(позже|раньше)\b',s)
    if not m:
        return None
    amount = m.group(1)
    if amount.startswith('полчас'):
        minutes=30
    elif amount in {'час','один час'}:
        minutes=60
    else:
        match=re.fullmatch(r'(\d{1,3})\s*(минут\w*|час\w*)',amount)
        if match is None:
            return None
        minutes=int(match[1])*(60 if match[2].startswith('час') else 1)
    if not 1 <= minutes <= 12*60:
        return None
    return -minutes if m.group(2)=='раньше' else minutes


def _user_supplied_date_anchor(text: str) -> bool:
    """Any explicit clock/day/date anchor prevents adopting an invented AI date."""
    s=text.casefold()
    return bool(re.search(
        r'\b(?:сегодня|завтра|послезавтра|понедельник\w*|вторник\w*|'
        r'сред(?:а|у|ы|е)|четверг\w*|пятниц\w*|суббот\w*|воскресень\w*)\b'
        r'|(?<!\d)\d{1,2}\.\d{1,2}(?:\.\d{2,4})?(?!\d)',s))


def _explicit_weekdays_in_text(text: str) -> set[int]:
    """Detect day names, not group adjectives (e.g. 'средней группе')."""
    patterns = (
        r'понедельник\w*', r'вторник\w*', r'сред(?:а|у|ы|е)',
        r'четверг\w*', r'пятниц\w*', r'суббот\w*', r'воскресень\w*',
    )
    value = text.casefold()
    return {i for i, pattern in enumerate(patterns) if re.search(r'\b(?:' + pattern + r')\b', value)}


def _source_explicit_new_end(text: str | None) -> bool:
    """Was the new ending actually stated, rather than hallucinated?"""
    s = ' '.join((text or '').casefold().split())
    if re.search(r'\b(?:до|законч\w*\s+в|окончани\w*\s+в|конец\s+в)\s*\d{1,2}[:.]\d{2}\b', s):
        return True
    return bool(re.search(r'\b\d{1,2}[:.]\d{2}\s*[–—-]\s*\d{1,2}[:.]\d{2}\b', s))


def _preserve_old_end_requested(source_text: str | None) -> bool:
    """Detect an explicit user request to keep the original end time."""
    s = ' '.join((source_text or '').casefold().replace('ё', 'е').split())
    return bool(re.search(
        r'\b(?:конец|окончани\w*|заканчива\w*|закончим|закончить)\s+'
        r'(?:(?:как\s+)?обычно|прежн\w*|без\s+изменени\w*)\b'
        r'|\b(?:конец|окончание)\s+остав\w*\s+(?:прежн\w*|без\s+изменени\w*)\b',
        s,
    ))


async def build_proposal(intent: ExtractedIntent, *, source_text: str | None = None) -> ProposalPayload:
    notes: list[str] = []
    status = "NEEDS_CONFIRMATION"
    relative_delta = relative_shift_minutes(source_text) if source_text else None
    if relative_delta is not None and intent.intent == IntentType.RESCHEDULE_EVENT:
        # LLM-supplied absolute clock is untrusted for a relative command.
        intent = intent.model_copy(update={'start_time': None, 'end_time': None})
    resolved = resolve_date_expression(intent.date_expression)
    if relative_delta is not None:
        if intent.intent != IntentType.RESCHEDULE_EVENT:
            notes.append('Уточните, какое существующее занятие нужно перенести')
            status = 'AMBIGUOUS'
        if not _user_supplied_date_anchor(source_text or ''):
            notes.append('Укажите конкретный день переноса: нельзя угадать его по старому контексту')
            status = 'AMBIGUOUS'
        # The model cannot silently select another weekday than the user's.
        named_days = _explicit_weekdays_in_text(source_text or '')
        if len(named_days) > 1:
            notes.append('Названо несколько дней: укажите одну тренировку для переноса')
            status = 'AMBIGUOUS'
        elif named_days and resolved and date.fromisoformat(resolved).weekday() not in named_days:
            notes.append('Выбранная ИИ дата не совпадает с днём в исходном сообщении')
            status = 'AMBIGUOUS'

    resolved_end = resolve_date_expression(intent.end_date_expression)
    resolved_valid_until = resolve_date_expression(intent.valid_until_expression)

    # Normalize known category names without destroying a genuinely new category.
    if intent.category or intent.title:
        _, display = await normalize_category(intent.category, title=intent.title, create_unknown=False)
        if display != "Другое" or not intent.category:
            intent = intent.model_copy(update={"category": display})

    # LLM hints must not block a completed and valid mutation. A pending
    # clarification clears its prior hint in main._try_continue_draft.
    if intent.ambiguity_reason:
        notes.append(intent.ambiguity_reason)
        status = "AMBIGUOUS"

    if intent.person and intent.person != "@family" and await person_id(intent.person) is None:
        notes.append(f"Неизвестный человек: {intent.person}")
        status = "AMBIGUOUS"

    if not validate_time(intent.start_time) or not validate_time(intent.end_time):
        notes.append("Некорректное время")
        status = "REJECT"
    if intent.start_time and intent.end_time and intent.start_time >= intent.end_time:
        notes.append("Время окончания должно быть позже начала")
        status = "REJECT"

    duty_error = proposal_issue(
        ('duty' if is_duty_text(intent.title or '') else category_key_for_value(intent.category or intent.title)), intent.intent.value,
        start_time=intent.start_time, end_time=intent.end_time,
        start_date=resolved, end_date=resolved_end, source_text=source_text,
    )
    if duty_error:
        notes.append(duty_error)
        status = 'REJECT'

    mutation_intents = {IntentType.CREATE_EVENT, IntentType.CREATE_RECURRING, IntentType.CANCEL_EVENT, IntentType.RESCHEDULE_EVENT, IntentType.ADD_HOLIDAY, IntentType.CLEAR_SCHEDULE, IntentType.EDIT_SCHEDULE_ITEM}
    if intent.intent in mutation_intents and intent.intent not in {IntentType.CREATE_RECURRING, IntentType.ADD_HOLIDAY, IntentType.CLEAR_SCHEDULE} and not resolved:
        notes.append("Не удалось однозначно определить дату")
        status = "AMBIGUOUS"

    if intent.intent in {IntentType.CREATE_EVENT, IntentType.CREATE_RECURRING, IntentType.CANCEL_EVENT, IntentType.RESCHEDULE_EVENT, IntentType.CLEAR_SCHEDULE, IntentType.EDIT_SCHEDULE_ITEM} and not intent.person:
        notes.append("Не указан член семьи")
        status = "AMBIGUOUS"

    if intent.intent == IntentType.CLEAR_SCHEDULE and not resolved:
        resolved = datetime.now(ZoneInfo(get_settings().family_timezone)).date().isoformat()

    if intent.intent == IntentType.EDIT_SCHEDULE_ITEM:
        if not intent.original_reference:
            notes.append("Не указано, какое существующее занятие изменить")
            status = "AMBIGUOUS"
        if not resolved:
            notes.append("Не удалось однозначно определить дату изменяемого занятия")
            status = "AMBIGUOUS"

    if intent.intent == IntentType.CREATE_RECURRING:
        if not _weekdays(intent):
            notes.append("Не определены дни недели")
            status = "AMBIGUOUS"
        # A finite recurring schedule can safely start today if only the end was specified.
        if resolved_valid_until and not resolved:
            resolved = datetime.now(ZoneInfo(get_settings().family_timezone)).date().isoformat()
        if resolved and resolved_valid_until and resolved_valid_until < resolved:
            notes.append("Дата окончания расписания раньше даты начала")
            status = "REJECT"

    if intent.intent == IntentType.ADD_HOLIDAY and (not resolved or not resolved_end):
        notes.append("Для каникул нужен период начала и окончания")
        status = "AMBIGUOUS"

    if resolved and resolved_end and intent.intent == IntentType.CREATE_EVENT and resolved_end < resolved:
        notes.append("Дата окончания раньше даты начала")
        status = "REJECT"
    if intent.intent == IntentType.CREATE_EVENT:
        period_key = category_key_for_value(intent.category or intent.title)
        if period_key in {"vacation", "school_holiday"}:
            if not resolved or not resolved_end:
                notes.append("Для отпуска/каникул нужен период начала и окончания")
                status = "AMBIGUOUS"
            elif resolved_end < resolved:
                notes.append("Дата окончания периода раньше даты начала")
                status = "REJECT"
            elif intent.person:
                pid_period = await person_id(intent.person)
                if pid_period:
                    async with connection() as db:
                        duplicate = await (
                            await db.execute(
                                """
                                SELECT id FROM events
                                WHERE person_id=? AND category_key=?
                                  AND event_date=? AND COALESCE(end_date,event_date)=?
                                  AND status='active' AND deleted_at IS NULL
                                LIMIT 1
                                """,
                                (pid_period, period_key, resolved, resolved_end),
                            )
                        ).fetchone()
                    if duplicate:
                        notes.append("Такой период уже существует")
                        status = "CONFLICT"

    target_type = None
    target_id = None
    target_summary = None
    target_before = None
    # Resolving the concrete row before presenting a confirmation is mandatory
    # for cancellation and moves as well as for manual text edits.
    if (intent.intent in {IntentType.CANCEL_EVENT, IntentType.RESCHEDULE_EVENT}
            and status not in {'REJECT', 'AMBIGUOUS'}):
        reference = intent.original_reference or intent.title or intent.category
        if not reference:
            notes.append('Не указано, какое существующее занятие изменить')
            status = 'AMBIGUOUS'
        else:
            lookup = intent.model_copy(update={'original_reference': reference})
            target_type, target_id, target_summary, found_notes = await _resolve_edit_target(lookup, resolved)
            if found_notes or target_id is None:
                notes.extend(found_notes or ['Цель изменения не найдена'])
                status = 'AMBIGUOUS'
            else:
                target_before = await _mutation_target_snapshot(target_type, target_id, resolved)
                if not target_before or target_before.get('override',{} ) and target_before['override'].get('action') in {'cancel','move'}:
                    notes.append('Занятие уже перенесено или отменено; откройте его заново')
                    status = 'AMBIGUOUS'
                elif intent.intent == IntentType.RESCHEDULE_EVENT and relative_delta is not None:
                    old_start, old_end = _effective_target_clocks(target_before)
                    if old_start and old_end:
                        try:
                            start = _shifted_clock(old_start, relative_delta)
                            end = _shifted_clock(old_end, relative_delta)
                            _assert_valid_interval(start, end)
                            intent = intent.model_copy(update={'start_time': start, 'end_time': end})
                        except ValueError as exc:
                            notes.append(str(exc))
                            status = 'AMBIGUOUS'
                    else:
                        notes.append('Неизвестна длительность исходного занятия. Во сколько оно закончится?')
                        status = 'AMBIGUOUS'
                elif intent.intent == IntentType.RESCHEDULE_EVENT and intent.start_time:
                    old_start, old_end = _effective_target_clocks(target_before)
                    override = target_before.get('override') or {}
                    # 'Only start' is a deliberate user choice, not a missing
                    # duration to be inferred from the base weekly template.
                    explicitly_no_end = (target_type == 'template'
                                         and override.get('action') == 'modify'
                                         and override.get('new_end_time') == '')
                    preserve_end = _preserve_old_end_requested(source_text)
                    # The original user text wins over LLM-generated end times.
                    # A single requested new start does not authorize the model
                    # to supply an unrelated new end for the occurrence.
                    source_has_explicit_end = _source_explicit_new_end(source_text)
                    if preserve_end:
                        if old_end:
                            try:
                                _assert_valid_interval(intent.start_time, old_end)
                                intent = intent.model_copy(update={'end_time': old_end})
                            except ValueError as exc:
                                notes.append(str(exc)); status = 'AMBIGUOUS'
                        elif explicitly_no_end:
                            notes.append('У занятия нет окончания: нельзя сохранить прежний конец')
                            status = 'AMBIGUOUS'
                        else:
                            notes.append('Прежнее время окончания неизвестно; уточните его')
                            status = 'AMBIGUOUS'
                    elif explicitly_no_end and old_start and not source_has_explicit_end:
                        # Keep end_time=None even if the LLM invented an end.
                        # Commit inherits the explicit '' from this occurrence.
                        intent = intent.model_copy(update={'end_time': None})
                    elif intent.end_time is not None:
                        # The user explicitly supplied an interval; trust the
                        # validated intent only if an actual end is in source.
                        if source_text and not source_has_explicit_end:
                            intent = intent.model_copy(update={'end_time': None})
                            if old_start and old_end:
                                try:
                                    intent = intent.model_copy(update={
                                        'end_time': _end_preserving_duration(old_start, old_end, intent.start_time)
                                    })
                                except ValueError as exc:
                                    notes.append(str(exc)); status = 'AMBIGUOUS'
                            else:
                                notes.append('Время окончания не указано; уточните')
                                status = 'AMBIGUOUS'
                    elif old_start and old_end:
                        try:
                            intent = intent.model_copy(update={'end_time': _end_preserving_duration(old_start,old_end,intent.start_time)})
                        except ValueError as exc:
                            notes.append(str(exc))
                            status = 'AMBIGUOUS'
                    else:
                        notes.append('Неизвестна длительность исходного занятия. Во сколько оно закончится?')
                        status = 'AMBIGUOUS'
                elif intent.intent == IntentType.RESCHEDULE_EVENT and not intent.start_time:
                    # Pure date move is valid; the old time is retained at commit.
                    pass
    if intent.intent == IntentType.EDIT_SCHEDULE_ITEM and status != "REJECT":
        target_type, target_id, target_summary, target_notes = await _resolve_edit_target(intent, resolved)
        if target_notes:
            notes.extend(target_notes)
            status = "AMBIGUOUS"
        elif target_id is None:
            status = "AMBIGUOUS"
        else:
            target_before = await _mutation_target_snapshot(target_type, target_id, resolved)
            if target_before is None:
                status = "AMBIGUOUS"
                notes.append("Занятие изменилось: откройте его заново")

    return ProposalPayload(
        intent=intent,
        resolved_date=resolved,
        resolved_end_date=resolved_end,
        resolved_valid_until=resolved_valid_until,
        validation_status=status,
        validation_notes=notes,
        target_type=target_type,
        target_id=target_id,
        target_summary=target_summary,
        target_before=target_before,
    )


def _clean_import_title(value: str) -> str:
    value = re.sub(r"\s+", " ", (value or "").strip())
    value = value.strip(" \t|•·;:")
    return value[:180] or "Событие"


def _normalize_import_record(record: ImportedRecord, document_type: str) -> ImportedRecord:
    updates: dict[str, Any] = {"title": _clean_import_title(record.title)}
    doc = (document_type or "").casefold()
    if "school" in doc or "школь" in doc:
        updates["category"] = "Школа"
        # A dated school row is a concrete event for that day, not a permanent
        # weekly template. This is important for PDFs titled with an exact week.
        if record.date_expression:
            updates["kind"] = "event"
            updates["weekday"] = None
            updates["weekdays"] = []
    return record.model_copy(update=updates)


def _record_to_intent(record: ImportedRecord, default_person: str | None) -> ExtractedIntent:
    intent_type = {
        "event": IntentType.CREATE_EVENT,
        "recurring": IntentType.CREATE_RECURRING,
        "holiday": IntentType.CREATE_EVENT,
    }[record.kind]
    category = record.category
    title = record.title
    if record.kind == "holiday":
        category = category or "Каникулы"
        title = title or "Каникулы"
    return ExtractedIntent(
        intent=intent_type,
        person=record.person or default_person,
        category=category,
        title=title,
        date_expression=record.date_expression,
        end_date_expression=record.end_date_expression,
        valid_until_expression=record.valid_until_expression,
        start_time=record.start_time,
        end_time=record.end_time,
        weekday=record.weekday,
        weekdays=record.weekdays,
        sequence_no=record.sequence_no,
        location=record.location,
        notes=record.notes,
        source_confidence=record.confidence,
        source_provenance=record.provenance,
        source_evidence=record.source_evidence,
    )


async def build_batch_proposal(
    extraction: BatchExtraction,
    source_type: BatchSourceType,
    *,
    forced_person: str | None = None,
    forced_person_id: int | None = None,
    forced_category: str | None = None,
    forced_category_key: str | None = None,
    import_mode: str = "add",
) -> BatchProposalPayload:
    settings = get_settings()
    items: list[ProposalPayload] = []
    notes = list(extraction.warnings)
    for record in extraction.records[: settings.batch_max_items]:
        record = _normalize_import_record(record, extraction.document_type)
        updates = {}
        if forced_person:
            updates["person"] = forced_person
        if forced_category:
            updates["category"] = forced_category
        if updates:
            record = record.model_copy(update=updates)
        item = await build_proposal(_record_to_intent(record, forced_person or extraction.inferred_person))
        # PDF/image time extraction is not source-grounded end-to-end for duty.
        # A seemingly valid one-day preview could silently lose an overnight end.
        if (category_key_for_value(item.intent.category or item.intent.title) == 'duty'
                or is_duty_text(item.intent.title or '')):
            item = item.model_copy(update={
                'validation_status': 'REJECT',
                'validation_notes': [*item.validation_notes,
                   'Импорт дежурств из PDF/фото пока недоступен. Введите одно дежурство текстом.'],
            })
        items.append(item)
    if not items:
        return BatchProposalPayload(
            source_type=source_type,
            source_summary=extraction.summary,
            items=[],
            validation_status="AMBIGUOUS",
            validation_notes=[*notes, "Не найдено ни одной календарной записи"],
        )
    low_conf = [
        i for i in items
        if i.intent.source_confidence is not None and i.intent.source_confidence < settings.low_confidence_threshold
    ]
    if low_conf:
        notes.append(f"Низкая уверенность распознавания: {len(low_conf)} из {len(items)} записей — проверьте отмеченные строки")
    statuses = {i.validation_status for i in items}
    if "REJECT" in statuses:
        overall = "REJECT"
    elif "AMBIGUOUS" in statuses or "CONFLICT" in statuses:
        overall = "AMBIGUOUS"
    else:
        overall = "NEEDS_CONFIRMATION"
    bad = sum(i.validation_status not in {"SAFE", "NEEDS_CONFIRMATION"} for i in items)
    if bad:
        notes.append(f"Требуют уточнения: {bad} из {len(items)} записей")
    return BatchProposalPayload(
        source_type=source_type,
        source_summary=extraction.summary,
        items=items,
        validation_status=overall,
        validation_notes=notes,
        import_mode="replace" if import_mode == "replace" else "add",
        recipient_person_id=forced_person_id,
        category_key=forced_category_key,
    )


async def _find_template_tx(db, person: str, category: str | None, target_date: str) -> dict | None:
    pid = await person_id(person, db=db)
    if not pid:
        return None
    target = date.fromisoformat(target_date)
    rows = await (
        await db.execute(
            """
            SELECT * FROM schedule_templates
            WHERE person_id=? AND weekday=? AND active=1
              AND (valid_from IS NULL OR valid_from<=?)
              AND (valid_until IS NULL OR valid_until>=?)
              AND (COALESCE(week_parity,'all')='all' OR week_parity=?)
            """,
            (pid, target.weekday(), target_date, target_date,
             'even' if target.isocalendar().week % 2 == 0 else 'odd'),
        )
    ).fetchall()
    candidates = [dict(r) for r in rows]
    if category:
        exact = [r for r in candidates if category.casefold() in r["category"].casefold() or category.casefold() in r["title"].casefold()]
        if len(exact) == 1:
            return exact[0]
    return candidates[0] if len(candidates) == 1 else None


def _public_event_snapshot(ev: dict) -> dict:
    return {k: ev.get(k) for k in ["id", "category", "title", "event_date", "end_date", "start_time", "end_time", "sequence_no", "location", "status"]}


async def _apply_payload_tx(db, payload: ProposalPayload, proposal_id: int, actor_user_id: int, *, skip_existing: bool = False) -> list[dict[str, Any]]:
    settings = get_settings()
    if payload.validation_status not in {"SAFE", "NEEDS_CONFIRMATION"}:
        raise ValueError(f"Нельзя применить запись со статусом {payload.validation_status}")
    intent = payload.intent
    pid = await person_id(intent.person, db=db) if intent.person else None
    cat_key, cat_display = await normalize_category(intent.category, title=intent.title, create_unknown=True, db=db)
    # We store readable canonical display names in existing v0.x tables for backwards compatibility.
    category = cat_display
    applied: list[dict[str, Any]] = []

    if intent.intent == IntentType.CREATE_EVENT:
        if (not pid and intent.person != "@family") or not payload.resolved_date:
            raise ValueError("Не хватает человека или даты")
        # The check is inside BEGIN IMMEDIATE; separate proposals must not
        # create a byte-identical one-off event, even for single-item actions.
        rows = await (await db.execute(
                """SELECT title,category,category_key,end_date,start_time,end_time,sequence_no,location
                   FROM events WHERE person_id IS ? AND event_date=?
                     AND status='active' AND deleted_at IS NULL""",
                (pid, payload.resolved_date),
            )).fetchall()
        for row in rows:
            if (str(row['title']).strip().casefold() == str(intent.title or category).strip().casefold()
                    and (row['category_key'] == cat_key or str(row['category']).strip().casefold() == category.strip().casefold())
                    and row['end_date'] == payload.resolved_end_date
                    and row['start_time'] == intent.start_time and row['end_time'] == intent.end_time
                    and row['sequence_no'] == intent.sequence_no
                    and (row['location'] or '') == (intent.location or '')):
                    if skip_existing:
                        return []
                    raise ValueError("Такое занятие уже существует на эту дату и время")
        cur = await db.execute(
            """
            INSERT INTO events(person_id,category,category_key,title,event_date,end_date,start_time,end_time,sequence_no,timezone,location,notes,source)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (pid, category, cat_key, intent.title or category, payload.resolved_date, payload.resolved_end_date,
             intent.start_time, intent.end_time, intent.sequence_no, settings.family_timezone, intent.location, intent.notes, f"proposal:{proposal_id}"),
        )
        entity_id = int(cur.lastrowid)
        after = {"event_id": entity_id, "title": intent.title or category, "date": payload.resolved_date,
                 "end_date": payload.resolved_end_date, "time": intent.start_time, "end_time": intent.end_time,
                 "sequence_no": intent.sequence_no, "person": intent.person, "category": category, "category_key": cat_key,
                 "location": intent.location}
        await insert_audit_tx(db, actor_user_id, "create", "event", entity_id, after, proposal_id=proposal_id)
        applied.append(after)
        return applied

    if intent.intent == IntentType.CREATE_RECURRING:
        if not pid or not _weekdays(intent):
            raise ValueError("Не хватает человека или дней недели")
        ids: list[int] = []
        # Unbounded BMX text imports mean "from now on", not "since year 0001".
        # Store this origin so the date semantics used by dedup and agenda agree.
        bmx_from = (payload.resolved_date or
                    datetime.now(ZoneInfo(settings.family_timezone)).date().isoformat()) if cat_key == 'bmx' else payload.resolved_date
        for weekday in _weekdays(intent):
            # Transactional idempotence: a repeated group/file import must not
            # create an identical active weekly template. BEGIN IMMEDIATE is
            # held by apply_proposal_atomic, so concurrent confirmations serialize.
            # BMX recurring templates have a stable identity independent of
            # title spellings, sequence_no, dates and SQLite's ASCII-only NOCASE.
            # Non-BMX templates retain the narrower exact-idempotence rule.
            if cat_key == 'bmx' and intent.start_time and intent.end_time:
                existing = await (await db.execute(
                    """
                    SELECT id, valid_from, valid_until, week_parity, category, category_key
                    FROM schedule_templates
                    WHERE person_id=? AND weekday=? AND active=1
                      AND start_time=? AND end_time=?
                    """, (pid, weekday, intent.start_time, intent.end_time)
                )).fetchall()
                prior = None
                for old in existing:
                    old_cat = category_key_for_value(old['category_key'] or old['category'])
                    if old_cat != 'bmx':
                        continue
                    old_from, old_until = old['valid_from'], old['valid_until']
                    new_from, new_until = bmx_from, payload.resolved_valid_until
                    if ((old_until and new_from and old_until < new_from)
                        or (new_until and old_from and new_until < old_from)):
                        continue  # genuinely disjoint seasons
                    # Current import format describes every week; an even/odd
                    # existing series cannot cover it without duplicate dates.
                    covers = ((not old_from or (new_from is not None and old_from <= new_from))
                              and (not old_until or (new_until is not None and old_until >= new_until))
                              and (old['week_parity'] or 'all') == 'all')
                    if not covers:
                        raise ValueError('BMX: новое расписание частично пересекается с существующей серией. '
                                         'Укажите границы периода или отредактируйте старую серию вручную.')
                    prior = old
                    break
            else:
                prior = await (await db.execute(
                    """
                    SELECT id, title, category, category_key FROM schedule_templates
                    WHERE person_id=? AND weekday=? AND active=1
                      AND start_time IS ? AND end_time IS ?
                      AND sequence_no IS ?
                      AND valid_from IS ? AND valid_until IS ?
                    """,
                    (pid, weekday, intent.start_time, intent.end_time,
                     intent.sequence_no, bmx_from, payload.resolved_valid_until),
                )).fetchall()
                prior = next((r for r in prior
                              if str(r['title']).strip().casefold() == str(intent.title or category).strip().casefold()
                              and (r['category_key'] == cat_key or
                                   str(r['category']).strip().casefold() == str(category).strip().casefold())), None)
            if prior:
                if skip_existing:
                    continue
                raise ValueError(
                    "Такая регулярная запись уже существует. "
                    "Повторный импорт не выполнен; ничего не изменено."
                )
            cur = await db.execute(
                """
                INSERT INTO schedule_templates(
                    person_id,category,category_key,title,weekday,start_time,end_time,sequence_no,valid_from,valid_until,timezone,
                    suspend_on_school_holiday,source
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (pid, category, cat_key, intent.title or category, weekday, intent.start_time, intent.end_time, intent.sequence_no,
                 bmx_from, payload.resolved_valid_until, settings.family_timezone,
                 1 if cat_key == "school" or "школ" in ((intent.category or "") + " " + (intent.title or "")).casefold() else 0,
                 f"proposal:{proposal_id}"),
            )
            ids.append(int(cur.lastrowid))
        after = {"template_ids": ids, "title": intent.title or category, "weekdays": _weekdays(intent),
                 "time": intent.start_time, "sequence_no": intent.sequence_no, "valid_from": bmx_from,
                 "valid_until": payload.resolved_valid_until, "person": intent.person, "category": category, "category_key": cat_key}
        if ids:
            await insert_audit_tx(db, actor_user_id, "create", "schedule_template", ids[0], after, proposal_id=proposal_id)
            applied.append(after)
        return applied

    if intent.intent == IntentType.CLEAR_SCHEDULE:
        if not pid:
            raise ValueError("Не хватает человека")
        start_date = payload.resolved_date or datetime.now(ZoneInfo(settings.family_timezone)).date().isoformat()
        end_date = payload.resolved_end_date
        category_key = category_key_for_value(intent.category) if intent.category else None

        if category_key in {"vacation", "school_holiday"}:
            event_sql = """
                SELECT e.* FROM events e
                WHERE e.person_id=? AND e.status='active' AND e.deleted_at IS NULL
                  AND COALESCE(e.end_date,e.event_date)>=?
            """
        else:
            event_sql = """
                SELECT e.* FROM events e
                WHERE e.person_id=? AND e.status='active' AND e.deleted_at IS NULL
                  AND e.event_date>=?
            """
        params: list[Any] = [pid, start_date]
        if not category_key:
            event_sql += " AND COALESCE(e.category_key,'') NOT IN ('vacation','school_holiday')"
        if end_date:
            event_sql += " AND e.event_date<=?"
            params.append(end_date)
        if category_key:
            event_sql += " AND (e.category_key=? OR e.category=? COLLATE NOCASE)"
            params += [category_key, category]
        event_rows = [dict(r) for r in await (await db.execute(event_sql, tuple(params))).fetchall()]
        event_ids = [int(r["id"]) for r in event_rows]
        if event_ids:
            marks = ",".join("?" for _ in event_ids)
            await db.execute(
                f"UPDATE events SET status='cancelled',closed_by=?,updated_at=CURRENT_TIMESTAMP WHERE id IN ({marks})",
                (proposal_id, *event_ids),
            )

        template_sql = """
            SELECT * FROM schedule_templates
            WHERE person_id=? AND active=1
        """
        tparams: list[Any] = [pid]
        if not category_key:
            template_sql += " AND COALESCE(category_key,'') NOT IN ('vacation','school_holiday')"
        if category_key:
            template_sql += " AND (category_key=? OR category=? COLLATE NOCASE)"
            tparams += [category_key, category]
        templates = [dict(r) for r in await (await db.execute(template_sql, tuple(tparams))).fetchall()]

        template_ids: list[int] = []
        override_count = 0
        if end_date:
            # A bounded clear should not destroy a template after the requested window.
            start_obj = date.fromisoformat(start_date)
            end_obj = date.fromisoformat(end_date)
            for t in templates:
                d = start_obj
                while d <= end_obj:
                    if d.weekday() == int(t["weekday"]):
                        await db.execute(
                            """
                            INSERT INTO overrides(template_id,original_date,action,source)
                            VALUES(?,?,'cancel',?)
                            ON CONFLICT(template_id,original_date) DO UPDATE SET
                                action='cancel',source=excluded.source
                            """,
                            (t["id"], d.isoformat(), f"proposal:{proposal_id}"),
                        )
                        override_count += 1
                    d += timedelta(days=1)
        else:
            cutoff = (date.fromisoformat(start_date) - timedelta(days=1)).isoformat()
            for t in templates:
                # Preserve historical occurrences when this template has already
                # been active before the clear date.
                if t.get("valid_from") is None or str(t.get("valid_from")) <= cutoff:
                    await db.execute(
                        """
                        UPDATE schedule_templates
                        SET valid_until=CASE
                            WHEN valid_until IS NULL OR valid_until>? THEN ?
                            ELSE valid_until END,
                            closed_by=?,updated_at=CURRENT_TIMESTAMP
                        WHERE id=? AND active=1
                        """,
                        (cutoff, cutoff, proposal_id, t["id"]),
                    )
                else:
                    await db.execute(
                        """
                        UPDATE schedule_templates
                        SET active=0,closed_by=?,updated_at=CURRENT_TIMESTAMP
                        WHERE id=? AND active=1
                        """,
                        (proposal_id, t["id"]),
                    )
                template_ids.append(int(t["id"]))

        after = {
            "person": intent.person,
            "category": intent.category or "Все категории",
            "from": start_date,
            "to": end_date,
            "events_cancelled": len(event_ids),
            "templates_closed": len(template_ids),
            "occurrences_cancelled": override_count,
        }
        await insert_audit_tx(db, actor_user_id, "clear_schedule", "schedule", pid, after, proposal_id=proposal_id)
        applied.append(after)
        return applied

    if intent.intent == IntentType.EDIT_SCHEDULE_ITEM:
        if not intent.person or not payload.resolved_date or not payload.target_type or not payload.target_id:
            raise ValueError("Цель изменения не была однозначно определена до подтверждения")
        pid_local = await person_id(intent.person, db=db)
        if not pid_local:
            raise ValueError("Человек не найден")

        if payload.target_type == "template":
            template = await (
                await db.execute(
                    """
                    SELECT * FROM schedule_templates
                    WHERE id=? AND person_id=? AND active=1
                    """,
                    (payload.target_id, pid_local),
                )
            ).fetchone()
            if not template:
                raise ValueError("Занятие уже изменено; откройте правку заново")
            before = {
                "template_id": template["id"], "person": intent.person,
                "title": template["title"], "date": payload.resolved_date,
                "start_time": template["start_time"], "end_time": template["end_time"],
                "category": template["category"],
            }
            existing_ov = await (await db.execute(
                "SELECT * FROM overrides WHERE template_id=? AND original_date=?",
                (template["id"], payload.resolved_date),
            )).fetchone()
            if existing_ov and existing_ov["action"] in {"move", "cancel"}:
                raise ValueError("Занятие уже перенесено или отменено. Откройте его заново для редактирования")
            eff_start = intent.start_time if intent.start_time is not None else (existing_ov["new_start_time"] if existing_ov else None)
            eff_end = intent.end_time if intent.end_time is not None else (existing_ov["new_end_time"] if existing_ov else None)
            eff_title = intent.title if intent.title is not None else (existing_ov["title_override"] if existing_ov else None)
            eff_location = intent.location if intent.location is not None else (existing_ov["location_override"] if existing_ov else None)
            _assert_valid_interval(eff_start if eff_start is not None else template['start_time'],
                                   eff_end if eff_end is not None else template['end_time'])
            category_override = (intent.category if intent.category and intent.category.casefold() != template["category"].casefold()
                                 else (existing_ov["category_override"] if existing_ov else None))
            await db.execute(
                """
                INSERT INTO overrides(
                    template_id,original_date,action,new_start_time,new_end_time,
                    title_override,location_override,category_override,source
                ) VALUES(?,?,'modify',?,?,?,?,?,?)
                ON CONFLICT(template_id,original_date) DO UPDATE SET
                    action='modify',new_date=NULL,
                    new_start_time=excluded.new_start_time,
                    new_end_time=excluded.new_end_time,
                    title_override=excluded.title_override,
                    location_override=excluded.location_override,
                    category_override=excluded.category_override,
                    source=excluded.source
                """,
                (
                    template["id"], payload.resolved_date,
                    eff_start, eff_end,
                    eff_title, eff_location, category_override,
                    f"proposal:{proposal_id}",
                ),
            )
            after = {
                **before,
                "title": eff_title or template["title"],
                "start_time": (eff_start or None) if eff_start is not None else template["start_time"],
                "end_time": (eff_end or None) if eff_end is not None else template["end_time"],
                "location": eff_location,
                "category": category_override or template["category"],
                "status": "modified",
            }
            await insert_audit_tx(
                db, actor_user_id, "edit", "override", int(template["id"]),
                after, proposal_id=proposal_id, before=before
            )
            applied.append(after)
            return applied

        ev = await (
            await db.execute(
                """
                SELECT * FROM events
                WHERE id=? AND person_id=? AND status='active' AND deleted_at IS NULL
                """,
                (payload.target_id, pid_local),
            )
        ).fetchone()
        if not ev:
            raise ValueError("Событие уже изменено; откройте правку заново")
        ev = dict(ev)
        before = _public_event_snapshot(ev)
        new_title = intent.title or ev["title"]
        new_category_key, new_category = await normalize_category(
            intent.category or ev["category"], title=new_title, create_unknown=True, db=db
        )
        _assert_valid_interval(intent.start_time if intent.start_time is not None else ev['start_time'],
                               intent.end_time if intent.end_time is not None else ev['end_time'])
        await db.execute(
            """
            UPDATE events SET
                title=?, category=?, category_key=?,
                start_time=COALESCE(?,start_time),
                end_time=COALESCE(?,end_time),
                location=COALESCE(?,location),
                updated_at=CURRENT_TIMESTAMP
            WHERE id=? AND person_id=? AND status='active' AND deleted_at IS NULL
            """,
            (
                new_title, new_category, new_category_key,
                intent.start_time, intent.end_time, intent.location,
                ev["id"], pid_local,
            ),
        )
        after = {
            **before,
            "title": new_title,
            "category": new_category,
            "start_time": intent.start_time or ev.get("start_time"),
            "end_time": intent.end_time or ev.get("end_time"),
            "location": intent.location or ev.get("location"),
        }
        await insert_audit_tx(
            db, actor_user_id, "edit", "event", int(ev["id"]),
            after, proposal_id=proposal_id, before=before
        )
        applied.append(after)
        return applied

    if intent.intent in {IntentType.CANCEL_EVENT, IntentType.RESCHEDULE_EVENT}:
        if not intent.person or not payload.resolved_date:
            raise ValueError("Не хватает человека или исходной даты")
        template = None
        if payload.target_type == 'template' and payload.target_id is not None:
            found = await (await db.execute(
                'SELECT * FROM schedule_templates WHERE id=? AND active=1',
                (payload.target_id,))).fetchone()
            if found:
                template = dict(found)
        if template:
            existing = await (await db.execute(
                "SELECT * FROM overrides WHERE template_id=? AND original_date=?", (template["id"], payload.resolved_date)
            )).fetchone()
            before = {"template_id": template["id"], "person": intent.person, "category": template["category"],
                      "title": template["title"], "date": payload.resolved_date, "start_time": template["start_time"],
                      "end_time": template["end_time"], "existing_override": dict(existing) if existing else None}
            action_name = "cancel" if intent.intent == IntentType.CANCEL_EVENT else "move"
            new_date = payload.resolved_end_date if action_name == "move" and payload.resolved_end_date else payload.resolved_date
            keep_title = (intent.title if intent.title and intent.title.casefold() not in
                          {str(template["title"]).casefold(), str(template["category"]).casefold()}
                          else (existing["title_override"] if existing and action_name == "move" else None))
            prev = existing is not None and existing['action'] in {'modify', 'move'}
            keep_start = intent.start_time if intent.start_time is not None else (existing['new_start_time'] if prev else None)
            keep_end = intent.end_time if intent.end_time is not None else (existing['new_end_time'] if prev else None)
            keep_loc = intent.location if intent.location is not None else (existing['location_override'] if prev else None)
            keep_cat = existing['category_override'] if prev else None
            if action_name == 'move':
                _assert_valid_interval(keep_start if keep_start is not None else template['start_time'],
                                       keep_end if keep_end is not None else template['end_time'])
            await db.execute(
                """
                INSERT INTO overrides(template_id,original_date,action,new_date,new_start_time,new_end_time,
                                      title_override,location_override,category_override,source)
                VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(template_id,original_date) DO UPDATE SET
                    action=excluded.action,new_date=excluded.new_date,new_start_time=excluded.new_start_time,
                    new_end_time=excluded.new_end_time,title_override=excluded.title_override,
                    location_override=excluded.location_override,category_override=excluded.category_override,
                    source=excluded.source
                """,
                (template['id'], payload.resolved_date, action_name,
                 new_date if action_name == 'move' else None,
                 keep_start if action_name == 'move' else None,
                 keep_end if action_name == 'move' else None,
                 keep_title if action_name == 'move' else None,
                 keep_loc if action_name == 'move' else None,
                 keep_cat if action_name == 'move' else None,
                 f'proposal:{proposal_id}'),
            )
            after = {"template_id": template["id"], "original_date": payload.resolved_date,
                     "new_date": new_date if action_name == "move" else None,
                     "new_time": intent.start_time if action_name == "move" else None,
                     "person": intent.person, "category": template["category"], "title": template["title"],
                     "status": "cancelled" if action_name == "cancel" else "moved"}
            await insert_audit_tx(db, actor_user_id, action_name, "override", int(template["id"]), after, proposal_id=proposal_id, before=before)
            applied.append(after)
            return applied

        rows = await (await db.execute(
            """
            SELECT e.* FROM events e
            WHERE e.person_id=? AND e.event_date=? AND e.status='active' AND e.deleted_at IS NULL
            """, (await person_id(intent.person, db=db), payload.resolved_date)
        )).fetchall()
        candidates = [dict(r) for r in rows]
        if intent.category:
            candidates = [r for r in candidates if intent.category.casefold() in r["category"].casefold() or intent.category.casefold() in r["title"].casefold()]
        candidates = [r for r in candidates if r['id'] == payload.target_id and payload.target_type == 'event']
        if len(candidates) != 1:
            raise ValueError("Не удалось однозначно найти исходное событие")
        ev = candidates[0]
        before = _public_event_snapshot(ev)
        if intent.intent == IntentType.CANCEL_EVENT:
            await db.execute("UPDATE events SET status='cancelled',updated_at=CURRENT_TIMESTAMP WHERE id=?", (ev["id"],))
            after = {**before, "status": "cancelled"}
            action = "cancel"
        else:
            new_date = payload.resolved_end_date or payload.resolved_date
            new_end_date = ev.get("end_date")
            if ev.get("end_date"):
                duration = date.fromisoformat(ev["end_date"]) - date.fromisoformat(ev["event_date"])
                new_end_date = (date.fromisoformat(new_date) + duration).isoformat()
            # An omitted time means KEEP, not CLEAR. Validate the merged values
            # before writing: 18:00 + an inherited 17:00 end is not a valid slot.
            _assert_valid_interval(
                intent.start_time if intent.start_time is not None else ev.get('start_time'),
                intent.end_time if intent.end_time is not None else ev.get('end_time'),
            )
            await db.execute(
                """UPDATE events SET event_date=?,end_date=?,start_time=COALESCE(?,start_time),
                   end_time=COALESCE(?,end_time),updated_at=CURRENT_TIMESTAMP WHERE id=?""",
                (new_date, new_end_date, intent.start_time, intent.end_time, ev["id"]),
            )
            after = {**before, "event_date": new_date, "end_date": new_end_date,
                     "start_time": intent.start_time or ev.get("start_time"), "end_time": intent.end_time or ev.get("end_time")}
            action = "move"
        await insert_audit_tx(db, actor_user_id, action, "event", int(ev["id"]), after, proposal_id=proposal_id, before=before)
        applied.append(after)
        return applied

    if intent.intent == IntentType.ADD_HOLIDAY:
        if not payload.resolved_date or not payload.resolved_end_date:
            raise ValueError("Не хватает периода")
        cur = await db.execute(
            "INSERT INTO holiday_periods(name,start_date,end_date,scope) VALUES(?,?,?,?)",
            (intent.title or "Школьные каникулы", payload.resolved_date, payload.resolved_end_date,
             "all" if "общ" in (intent.category or "").casefold() else "school"),
        )
        entity_id = int(cur.lastrowid)
        after = {"holiday_id": entity_id, "name": intent.title or "Школьные каникулы",
                 "start": payload.resolved_date, "end": payload.resolved_end_date}
        await insert_audit_tx(db, actor_user_id, "create", "holiday", entity_id, after, proposal_id=proposal_id)
        applied.append(after)
        return applied

    raise ValueError("Это не изменяющее действие")



async def _assert_payload_currently_applicable_tx(db, payload: ProposalPayload) -> None:
    """Re-check critical invariants against current DB state before any write.

    Proposal payloads are immutable snapshots, but people/categories/calendar state
    can change between preview and confirmation. Validate the entire batch first so
    no item starts applying before a later item is found invalid.
    """
    if payload.validation_status not in {"SAFE", "NEEDS_CONFIRMATION"}:
        raise ValueError(f"Нельзя применить запись со статусом {payload.validation_status}")

    intent = payload.intent
    if intent.intent in {IntentType.RESCHEDULE_EVENT, IntentType.CANCEL_EVENT, IntentType.EDIT_SCHEDULE_ITEM}:
        if payload.target_type not in {'event','template'} or payload.target_id is None or not payload.target_before:
            raise ValueError('Не определена подтверждённая цель изменения')
        current = await _mutation_target_snapshot(payload.target_type, payload.target_id,
                                                  payload.resolved_date or '',db=db)
        if current != payload.target_before:
            raise ValueError('Занятие изменилось с момента предпросмотра')
    mutation_intents = {
        IntentType.CREATE_EVENT,
        IntentType.CREATE_RECURRING,
        IntentType.CANCEL_EVENT,
        IntentType.RESCHEDULE_EVENT,
        IntentType.ADD_HOLIDAY,
        IntentType.CLEAR_SCHEDULE,
        IntentType.EDIT_SCHEDULE_ITEM,
    }
    # Check actual stored target category; model output may omit or mislabel duty.
    if intent.intent in {IntentType.CANCEL_EVENT, IntentType.RESCHEDULE_EVENT, IntentType.EDIT_SCHEDULE_ITEM} \
            and payload.target_type in {'event', 'template'} and payload.target_id is not None:
        table = 'events' if payload.target_type == 'event' else 'schedule_templates'
        saved = await (await db.execute(
            f'SELECT category,category_key,title FROM {table} WHERE id=?',
            (payload.target_id,))).fetchone()
        if saved and (category_key_for_value(saved['category_key'] or saved['category']) == 'duty'
                      or is_duty_text(saved['title'])):
            raise ValueError('DUTY_SAFETY_BLOCK: editing an existing duty is unsupported')
    if intent.intent == IntentType.CLEAR_SCHEDULE and intent.person:
        pid_clear = await person_id(intent.person, db=db)
        if pid_clear is not None:
            for table in ('events', 'schedule_templates'):
                saved_rows = await (await db.execute(
                    f'SELECT category,category_key,title FROM {table} WHERE person_id=?',
                    (pid_clear,))).fetchall()
                if any(category_key_for_value(x['category_key'] or x['category']) == 'duty'
                       or is_duty_text(x['title']) for x in saved_rows):
                    raise ValueError('DUTY_SAFETY_BLOCK: bulk clear would affect duties')
    if intent.intent not in mutation_intents:
        raise ValueError("В предложении нет изменяющего действия")

    if not validate_time(intent.start_time) or not validate_time(intent.end_time):
        raise ValueError("Некорректное время")
    # Recheck on confirm, including batches/imports and stale previews.
    duty_error = proposal_issue(
        ('duty' if is_duty_text(intent.title or '') else category_key_for_value(intent.category or intent.title)), intent.intent.value,
        start_time=intent.start_time, end_time=intent.end_time,
        start_date=payload.resolved_date, end_date=payload.resolved_end_date,
    )
    if duty_error:
        raise ValueError('DUTY_SAFETY_BLOCK: '+duty_error)
    _assert_valid_interval(intent.start_time, intent.end_time)

    if intent.intent in {
        IntentType.CREATE_EVENT,
        IntentType.CREATE_RECURRING,
        IntentType.CANCEL_EVENT,
        IntentType.RESCHEDULE_EVENT,
        IntentType.CLEAR_SCHEDULE,
        IntentType.EDIT_SCHEDULE_ITEM,
    }:
        if not (intent.person == "@family" and intent.intent == IntentType.CREATE_EVENT) and (not intent.person or await person_id(intent.person, db=db) is None):
            raise ValueError("Член семьи не найден или больше не активен")

    if intent.intent == IntentType.CREATE_EVENT and not payload.resolved_date:
        raise ValueError("Не хватает даты события")
    if intent.intent == IntentType.CREATE_EVENT:
        period_key = category_key_for_value(intent.category or intent.title)
        if period_key in {"vacation", "school_holiday"}:
            if not payload.resolved_end_date:
                raise ValueError("Не хватает даты окончания периода")
            if payload.resolved_end_date < payload.resolved_date:
                raise ValueError("Дата окончания периода раньше начала")
            pid_period = await person_id(intent.person, db=db)
            duplicate = await (
                await db.execute(
                    """
                    SELECT id FROM events
                    WHERE person_id=? AND category_key=?
                      AND event_date=? AND COALESCE(end_date,event_date)=?
                      AND status='active' AND deleted_at IS NULL
                    LIMIT 1
                    """,
                    (pid_period, period_key, payload.resolved_date, payload.resolved_end_date),
                )
            ).fetchone()
            if duplicate:
                raise ValueError("Такой период уже существует")

    if intent.intent == IntentType.CREATE_RECURRING:
        if not _weekdays(intent):
            raise ValueError("Не определены дни недели")
        if payload.resolved_date and payload.resolved_valid_until and payload.resolved_valid_until < payload.resolved_date:
            raise ValueError("Дата окончания расписания раньше даты начала")

    if intent.intent in {IntentType.CANCEL_EVENT, IntentType.RESCHEDULE_EVENT, IntentType.EDIT_SCHEDULE_ITEM} and not payload.resolved_date:
        raise ValueError("Не хватает исходной даты")

    if intent.intent == IntentType.ADD_HOLIDAY:
        if not payload.resolved_date or not payload.resolved_end_date:
            raise ValueError("Не хватает периода каникул")
        if payload.resolved_end_date < payload.resolved_date:
            raise ValueError("Дата окончания каникул раньше даты начала")



async def _replace_plan_tx(db, payload: BatchProposalPayload) -> dict[str, Any]:
    """Compute the exact same replacement rows and occurrences for preview and commit."""
    if not payload.items:
        raise ValueError('Нечего заменять')
    kinds = {i.intent.intent.value for i in payload.items}
    if 'create_event' in kinds and 'create_recurring' in kinds:
        raise ValueError('Нельзя заменять датированные и регулярные записи одним пакетом. Разделите импорт')
    people = {i.intent.person.strip().casefold() for i in payload.items if i.intent.person}
    if len(people) != 1 or any(not i.intent.person for i in payload.items):
        raise ValueError('Для замены нужен один однозначный получатель')
    pid = await person_id(payload.items[0].intent.person, db=db)
    if pid is None:
        raise ValueError('Получатель замены не найден')
    category_keys = {category_key_for_value(i.intent.category or i.intent.title) for i in payload.items}
    if payload.category_key:
        category_keys.add(payload.category_key)
    if len(category_keys) != 1:
        raise ValueError('Замена пакета с несколькими категориями неоднозначна')
    category_key = next(iter(category_keys))

    def matching(r):
        key = r['category_key'] or category_key_for_value(r['category'])
        return key == category_key or (r['category_key'] is None and category_key_for_value(r['category']) == category_key)

    window = replacement_window(payload.items)
    week_scope = (payload.replacement_scope or {}).get('week_scope')
    if week_scope:
        start_week = date.fromisoformat(week_scope['start'])
        end_week = date.fromisoformat(week_scope['end'])
        if start_week.weekday() != 0 or end_week != start_week + timedelta(days=6):
            raise ValueError('Некорректная неделя замены')
        if window and (window[0] < start_week or window[1] > end_week):
            raise ValueError('События выходят за выбранную неделю')
        window = (start_week, end_week)
    event_rows = []
    occurrences = []
    if window:
        first, last = window
        rows = await (await db.execute(
            """SELECT * FROM events
               WHERE person_id=? AND status='active' AND deleted_at IS NULL
               AND event_date<=? AND COALESCE(end_date,event_date)>=?""",
            (pid, last.isoformat(), first.isoformat()),
        )).fetchall()
        event_rows = [dict(r) for r in rows if matching(r)]
        spanning = [r for r in event_rows
                    if r['event_date'] < first.isoformat()
                    or (r['end_date'] or r['event_date']) > last.isoformat()]
        if spanning:
            raise ValueError(
                f'Замена затронет {len(spanning)} многодневных событий, выходящих за выбранный период. '
                'Разделите события или используйте добавление, чтобы сохранить даты вне периода'
            )
    rows = await (await db.execute(
        "SELECT * FROM schedule_templates WHERE person_id=? AND active=1",
        (pid,),
    )).fetchall()
    template_rows = [dict(r) for r in rows if matching(r)]
    if window and template_rows:
        # A moved occurrence may originate outside [first,last] but land inside
        # it. Never claim a clean replacement and leave such an item behind.
        template_ids_for_moves = [int(r['id']) for r in template_rows]
        placeholders = ','.join('?' for _ in template_ids_for_moves)
        incoming_moves = await (await db.execute(
            f"""SELECT template_id,original_date,new_date FROM overrides
                WHERE action='move' AND template_id IN ({placeholders})
                  AND new_date BETWEEN ? AND ?
                  AND (original_date < ? OR original_date > ?)""",
            (*template_ids_for_moves, first.isoformat(), last.isoformat(),
             first.isoformat(), last.isoformat()),
        )).fetchall()
        if incoming_moves:
            raise ValueError(
                f'В период замены перенесено {len(incoming_moves)} занятий из других дат. '
                'Разберите индивидуальные переносы перед заменой'
            )
    if window:
        for template in template_rows:
            occurrences.extend((int(template['id']), d.isoformat()) for d in template_occurrences(template, first, last))
        template_ids = sorted({tid for tid, _ in occurrences})
        if occurrences:
            # A previous individual move/modify cannot be silently overwritten by a replace.
            # Force the user to resolve it instead of deleting a moved occurrence.
            placeholders = ','.join('?' for _ in template_ids)
            existing = await (await db.execute(
                f"SELECT template_id,original_date,action FROM overrides WHERE template_id IN ({placeholders}) AND original_date BETWEEN ? AND ?",
                (*template_ids, first.isoformat(), last.isoformat()),
            )).fetchall()
            affected = set(occurrences)
            conflicts = [(r['template_id'], r['original_date']) for r in existing
                         if (r['template_id'], r['original_date']) in affected
                         and r['action'] in {'move', 'modify'}]
            if conflicts:
                raise ValueError(f'Замена затронет {len(conflicts)} вручную изменённых/перенесённых занятий. Сначала разберите их отдельно')
            cancelled = {(r['template_id'], r['original_date']) for r in existing if r['action'] == 'cancel'}
            occurrences = [occurrence for occurrence in occurrences if occurrence not in cancelled]
            template_ids = sorted({tid for tid, _ in occurrences})
    else:
        template_ids = [int(r['id']) for r in template_rows]
    return {'person_id': pid, 'category_key': category_key,
            'events_ids': [int(r['id']) for r in event_rows],
            'template_ids': template_ids, 'occurrences': occurrences,
            'event_snapshots': sorted(event_rows, key=lambda r: int(r['id'])),
            'template_snapshots': sorted(
                (r for r in template_rows if int(r['id']) in template_ids),
                key=lambda r: int(r['id'])),
            'window': window}


def _replace_impact_from_plan(plan: dict[str, Any]) -> dict[str, Any]:
    signature = hashlib.sha256(json.dumps({
        'events': sorted(plan['events_ids']),
        'templates': sorted(plan['template_ids']),
        'occurrences': sorted(plan['occurrences']),
        'event_snapshots': plan['event_snapshots'],
        'template_snapshots': plan['template_snapshots'],
        'window': [d.isoformat() for d in plan['window']] if plan['window'] else None,
        'category': plan['category_key'], 'person_id': plan['person_id'],
    }, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
    window = plan['window']
    event_count = len(plan['events_ids'])
    template_count = len(plan['template_ids'])
    if window:
        first, last = (d.isoformat() for d in window)
        occurrences = len(plan['occurrences'])
        return {'events': event_count, 'templates': template_count, 'occurrences': occurrences,
                'date_from': first, 'date_to': last, 'selection_sha256': signature,
                'summary': (f'Будут заменены {event_count} разовых записей; '
                            f'для {template_count} регулярных серий отменены {occurrences} появлений '
                            f'только за {first}–{last}.')}
    return {'events': 0, 'templates': template_count, 'occurrences': 0,
            'selection_sha256': signature,
            'summary': (f'Будут полностью отключены {template_count} регулярных серий этой категории, '
                        'в том числе будущие серии и их прежние появления в календаре. '
                        'Разовые события не затрагиваются.')}


async def batch_replace_impact(payload: BatchProposalPayload) -> dict[str, Any]:
    if not payload.items:
        return {'events': 0, 'templates': 0, 'summary': 'Нечего заменять.'}
    try:
        async with connection() as db:
            plan = await _replace_plan_tx(db, payload)
        return _replace_impact_from_plan(plan)
    except ValueError as exc:
        return {'events': 0, 'templates': 0, 'blocked': True, 'summary': str(exc)}


async def _apply_batch_replace_scope_tx(db, payload: BatchProposalPayload, proposal_id: int, actor_user_id: int) -> None:
    if payload.import_mode != 'replace' or not payload.items:
        return
    plan = await _replace_plan_tx(db, payload)
    impact = _replace_impact_from_plan(plan)
    frozen = payload.replacement_scope or {}
    # A stale preview must never silently delete a different selection.
    if not frozen.get('selection_sha256') or any(frozen.get(k) != impact.get(k) for k in
                      ('events', 'templates', 'date_from', 'date_to', 'occurrences', 'selection_sha256')):
        raise ValueError('Состав заменяемого расписания изменился. Создайте новый предварительный просмотр')
    pid = plan['person_id']
    before = {'person': payload.items[0].intent.person, 'category_key': plan['category_key'],
              'impact': impact}
    event_ids = plan['events_ids']
    if event_ids:
        placeholders = ','.join('?' for _ in event_ids)
        await db.execute(
            f"UPDATE events SET status='superseded',closed_by=?,updated_at=CURRENT_TIMESTAMP WHERE id IN ({placeholders})",
            (proposal_id, *event_ids),
        )
    if plan['window']:
        for template_id, original_date in plan['occurrences']:
            await db.execute(
                """INSERT INTO overrides(template_id,original_date,action,source)
                   VALUES(?,?,'cancel',?)
                   ON CONFLICT(template_id,original_date) DO UPDATE SET
                     action='cancel',new_date=NULL,new_start_time=NULL,new_end_time=NULL,
                     title_override=NULL,location_override=NULL,category_override=NULL,
                     source=excluded.source""",
                (template_id, original_date, f'replace:{proposal_id}'),
            )
        before.update({'event_ids': event_ids, 'template_occurrences_cancelled': len(plan['occurrences']),
                       'template_ids_in_range': plan['template_ids']})
    else:
        template_ids = plan['template_ids']
        if template_ids:
            placeholders = ','.join('?' for _ in template_ids)
            await db.execute(
                f"UPDATE schedule_templates SET active=0,closed_by=?,updated_at=CURRENT_TIMESTAMP WHERE id IN ({placeholders})",
                (proposal_id, *template_ids),
            )
        before.update({'template_ids': template_ids})
    await insert_audit_tx(db, actor_user_id, 'replace_scope', 'schedule', pid,
                          {'person': before['person'], 'category_key': plan['category_key'],
                           'new_items': len(payload.items)}, proposal_id=proposal_id, before=before)


async def _validate_duty_batch_tx(db, batch: BatchProposalPayload) -> None:
    """Transactional overlap/duplicate check after BEGIN IMMEDIATE, before any insert.

    This stronger check applies only to the new deterministic duty batch route.
    Other pre-existing proposal workflows retain their existing contracts.
    """
    from .agenda import agenda_for_date
    from .notification_rules import overlapping

    if batch.import_mode != 'add' or not 2 <= len(batch.items) <= 40:
        raise ValueError('DUTY_BATCH_INVALID_SCOPE')
    seen: set[tuple[str, str]] = set()
    current_day = datetime.now(ZoneInfo(get_settings().family_timezone)).date()
    for item in batch.items:
        intent = item.intent
        if (intent.intent != IntentType.CREATE_EVENT
                or category_key_for_value(intent.category or intent.title) != 'duty'
                or not intent.person or not item.resolved_date
                or item.resolved_end_date is not None):
            raise ValueError('DUTY_BATCH_UNEXPECTED_ENTRY')
        target = date.fromisoformat(item.resolved_date)
        if target < current_day:
            raise ValueError('DUTY_BATCH_DATE_IN_PAST_REOPEN_PREVIEW')
        identity = (intent.person.casefold(), target.isoformat())
        if identity in seen:
            raise ValueError('DUTY_BATCH_DUPLICATED_DATE')
        seen.add(identity)
        saved_items = await agenda_for_date(target, db=db)
        for saved in saved_items:
            if saved.person.casefold() != intent.person.casefold():
                continue
            if category_key_for_value(saved.category_key or saved.category) == 'duty':
                raise ValueError('DUTY_BATCH_EXISTING_DUTY_SAME_DAY')
            if overlapping(intent.start_time, intent.end_time,
                           saved.start_time, saved.end_time):
                raise ValueError('DUTY_BATCH_CONFLICT_AFTER_PREVIEW')


async def _assert_weekly_append_no_same_category_tx(db, payload: BatchProposalPayload) -> None:
    """Fail-closed on old unbounded occurrences, even if they appeared after preview.

    Called under BEGIN IMMEDIATE. Replacement is handled separately with
    bounded scoped overrides and a pinned fingerprint.
    """
    for item in payload.items:
        person = item.intent.person
        if not person or not item.resolved_date:
            raise ValueError('WEEK_ITEM_MISSING_DATE_OR_PERSON')
        pid = await person_id(person, db=db)
        if pid is None:
            raise ValueError('WEEK_PERSON_NOT_FOUND')
        day = item.resolved_date
        want = category_key_for_value(item.intent.category or item.intent.title)
        rows = await (await db.execute(
            """SELECT category,category_key FROM events
               WHERE person_id=? AND status='active' AND deleted_at IS NULL
                 AND event_date<=? AND COALESCE(end_date,event_date)>=?""",
            (pid, day, day),)).fetchall()
        if any(category_key_for_value(r['category_key'] or r['category']) == want for r in rows):
            raise ValueError('WEEK_APPEND_CONFLICT: выберите замену только выбранной недели')
        templates = await (await db.execute(
            """SELECT * FROM schedule_templates WHERE person_id=? AND active=1
               AND weekday=? AND (valid_from IS NULL OR valid_from<=?)
               AND (valid_until IS NULL OR valid_until>=?)""",
            (pid, date.fromisoformat(day).weekday(), day, day),)).fetchall()
        for saved in templates:
            if category_key_for_value(saved['category_key'] or saved['category']) != want:
                continue
            if not template_occurrences(saved, date.fromisoformat(day), date.fromisoformat(day)):
                continue
            override = await (await db.execute(
                'SELECT action FROM overrides WHERE template_id=? AND original_date=?',
                (saved['id'], day),)).fetchone()
            if override and override['action'] in {'cancel', 'move'}:
                continue
            raise ValueError('WEEK_APPEND_CONFLICT: действует старое повторяющееся расписание')


async def apply_proposal_atomic(proposal_id: int, actor_user_id: int) -> tuple[bool, str, ProposalPayload | BatchProposalPayload]:
    # v0.8.11 containment: a one-click legacy proposal must never bypass
    # the durable meaning/preview/approval protocol when AI edit is enabled.
    if get_settings().ai_edit_v0811_enabled:
        raise PermissionError("AI_EDIT_V0811_LEGACY_PROPOSAL_WRITE_BLOCKED")
    async with connection() as db:
        try:
            await db.execute("BEGIN IMMEDIATE")
            row = await (await db.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,))).fetchone()
            if not row:
                raise ValueError("Предложение не найдено")
            if row["status"] != "pending":
                raise ValueError("Предложение уже обработано")

            raw = json.loads(row["payload_json"])
            file_sha_row = await (await db.execute(
                "SELECT file_sha256 FROM wizard_sessions WHERE proposal_id=? AND file_sha256 IS NOT NULL ORDER BY id DESC LIMIT 1",
                (proposal_id,),
            )).fetchone()
            file_sha256 = str(file_sha_row["file_sha256"]) if file_sha_row and file_sha_row["file_sha256"] else None
            if file_sha256 and (raw.get('server_scope') or {}).get('mode') == 'WEEK':
                # The same trainer file may legitimately apply to another week.
                # Retain idempotence for the same file + exact chosen week.
                week_start = raw['server_scope']['start']
                file_sha256 = hashlib.sha256(
                    ('v0814:week:' + file_sha256 + ':' + week_start).encode('utf-8')
                ).hexdigest()
            if file_sha256:
                prior = await (await db.execute(
                    "SELECT proposal_id FROM import_commits WHERE file_sha256=?", (file_sha256,)
                )).fetchone()
                if prior and int(prior["proposal_id"]) != proposal_id:
                    raise ValueError("Этот файл уже был успешно импортирован")

            # P0: no model/parser/import may commit a new calendar record without
            # a server-sealed, user-selected period. Checked INSIDE transaction.
            from .schedule_scope import is_creation, validate_scope
            if is_creation(raw):
                from datetime import datetime as _dt, timezone as _tz
                created = _dt.fromisoformat(row['created_at']).replace(tzinfo=_tz.utc)
                if (_dt.now(_tz.utc) - created).total_seconds() > 3600:
                    raise ValueError('SCOPE_EXPIRED: предложение старше 60 минут')
                if int(row['requester_user_id']) != actor_user_id:
                    raise PermissionError('SCOPE_REQUESTER_ONLY')
                validate_scope(raw, int(row['requester_user_id']))
            is_batch = raw.get("proposal_kind") == "batch"
            payload: ProposalPayload | BatchProposalPayload
            if is_batch:
                payload = BatchProposalPayload.model_validate(raw)
                if payload.validation_status not in {"SAFE", "NEEDS_CONFIRMATION"}:
                    raise ValueError(f"Нельзя применить пакет со статусом {payload.validation_status}")
            else:
                # v0.1 compatibility: payload may be stored directly or under {proposal_kind:'single',payload:{...}}
                if raw.get("proposal_kind") == "single" and "payload" in raw:
                    raw = raw["payload"]
                payload = ProposalPayload.model_validate(raw)
                if payload.validation_status not in {"SAFE", "NEEDS_CONFIRMATION"}:
                    raise ValueError(f"Нельзя применить предложение со статусом {payload.validation_status}")

            # One-week append must not overlap old timeless BMX/school templates.
            # Do this again under the write lock, independently of the UI preview.
            scope_mode = (json.loads(row['payload_json']).get('server_scope') or {}).get('mode')
            if (scope_mode == 'WEEK' and isinstance(payload, BatchProposalPayload)
                    and payload.import_mode == 'add'):
                await _assert_weekly_append_no_same_category_tx(db, payload)

            # Revalidate every item before the first domain write. This keeps
            # batch confirmation all-or-nothing even if state changed after preview.
            if isinstance(payload, BatchProposalPayload):
                for item in payload.items:
                    await _assert_payload_currently_applicable_tx(db, item)
                if (payload.source_summary or '').startswith('Дежурства · '):
                    await _validate_duty_batch_tx(db, payload)
            else:
                await _assert_payload_currently_applicable_tx(db, payload)

            cur = await db.execute(
                "UPDATE proposals SET confirmed_by=?,confirmed_at=CURRENT_TIMESTAMP WHERE id=? AND status='pending'",
                (actor_user_id, proposal_id),
            )
            if cur.rowcount != 1:
                raise ValueError("Предложение уже обработано")

            if isinstance(payload, BatchProposalPayload):
                await _apply_batch_replace_scope_tx(db, payload, proposal_id, actor_user_id)
                actual = 0
                expected = 0
                for item in payload.items:
                    expected += (len(_weekdays(item.intent)) if item.intent.intent == IntentType.CREATE_RECURRING else 1)
                    made = await _apply_payload_tx(db, item, proposal_id, actor_user_id,
                                                   skip_existing=(payload.import_mode == 'add'))
                    actual += sum(len(x['template_ids']) if 'template_ids' in x else 1 for x in made)
            else:
                actual = None
                expected = None
                await _apply_payload_tx(db, payload, proposal_id, actor_user_id)

            await db.execute("UPDATE proposals SET status='applied' WHERE id=? AND status='pending'", (proposal_id,))
            if file_sha256:
                await db.execute(
                    "INSERT OR IGNORE INTO import_commits(file_sha256,proposal_id,inbox_id) VALUES(?,?,?)",
                    (file_sha256, proposal_id, row["inbox_id"]),
                )
            await db.commit()
            result_msg = (f'Добавлено занятий/событий: {actual}; пропущено существующих: {expected - actual}'
                          if actual is not None and payload.import_mode == 'add'
                          else f'Записано элементов пакета: {actual}' if actual is not None
                          else 'Изменение применено')
            return True, result_msg, payload
        except Exception:
            await db.rollback()
            raise

