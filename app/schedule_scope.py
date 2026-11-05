"""P0 calendar scope selection. Only trusted Telegram callbacks can seal a proposal.

No implicit FOREVER. WEEK materializes weekdays into dated events. Existing data
is never migrated or cleaned by this module.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .models import BatchProposalPayload, BatchSourceType, IntentType, ProposalPayload

CREATE_KINDS = {'create_event', 'create_recurring', 'add_holiday'}

def _items(raw: dict) -> list[dict]:
    source = raw.get('payload', raw) if raw.get('proposal_kind') == 'single' else raw
    return source.get('items') or ([source] if source.get('intent') else [])

def _kind(item: dict) -> str:
    return str((item.get('intent') or {}).get('intent') or '')

def is_creation(raw: dict) -> bool:
    return any(_kind(i) in CREATE_KINDS for i in _items(raw))

def has_recurring(raw: dict) -> bool:
    return any(_kind(i) == 'create_recurring' for i in _items(raw))

def _payload_fingerprint(raw: dict) -> str:
    # server_scope is a metadata envelope, not part of the immutable payload.
    content = {k: v for k, v in raw.items() if k != 'server_scope'}
    serialized = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(serialized.encode('utf-8')).hexdigest()

def monday_for(reference: date, shift: int = 0) -> date:
    if shift not in (0, 1):
        raise ValueError('Можно выбрать текущую или следующую неделю')
    return reference - timedelta(days=reference.weekday()) + timedelta(weeks=shift)

def _assert_iso(value: str) -> date:
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError('Дата должна быть в формате ГГГГ-ММ-ДД')
    return parsed

def parse_user_end(value: str) -> str:
    import re
    raw = value.strip()
    m = re.fullmatch(r'(\d{1,2})\.(\d{1,2})\.(\d{4})', raw)
    if m:
        day, month, year = map(int, m.groups())
        return date(year, month, day).isoformat()
    return _assert_iso(raw).isoformat()

def validate_scope(raw: dict, requester_id: int) -> None:
    """Called under BEGIN IMMEDIATE before every creation or replacement write."""
    items = _items(raw)
    if not any(_kind(i) in CREATE_KINDS for i in items):
        return
    scope = raw.get('server_scope')
    if not isinstance(scope, dict) or scope.get('origin') != 'telegram_callback_v0814':
        raise ValueError('SCOPE_REQUIRED: перед сохранением выберите срок действия')
    if scope.get('actor_id') != requester_id or scope.get('revision') != 1:
        raise ValueError('SCOPE_INVALID_OWNER_OR_REVISION')
    if scope.get('payload_sha256') != _payload_fingerprint(raw):
        raise ValueError('SCOPE_STALE_PAYLOAD')
    if raw.get('import_mode') == 'replace':
        if scope.get('mode') == 'WEEK':
            week = (raw.get('replacement_scope') or {}).get('week_scope') or {}
            if week != {'start': scope.get('start'), 'end': scope.get('end')}:
                raise ValueError('SCOPE_REPLACEMENT_OUTSIDE_WEEK')
        elif scope.get('mode') != 'ONCE':
            raise ValueError('SCOPE_UNBOUNDED_REPLACEMENT_FORBIDDEN')
    mode = scope.get('mode')
    if mode == 'ONCE':
        if any(_kind(i) not in {'create_event', 'add_holiday'} or not i.get('resolved_date') for i in items):
            raise ValueError('SCOPE_ONCE_REQUIRES_DATED_EVENTS')
        for item in items:
            _assert_iso(item['resolved_date'])
    elif mode == 'WEEK':
        start = _assert_iso(scope['start'])
        if start.weekday() != 0 or scope.get('end') != (start + timedelta(days=6)).isoformat():
            raise ValueError('SCOPE_INVALID_WEEK')
        if not items or any(_kind(i) != 'create_event' for i in items):
            raise ValueError('SCOPE_WEEK_REQUIRES_MATERIALIZED_EVENTS')
        for item in items:
            day = _assert_iso(item['resolved_date'])
            if not start <= day <= start + timedelta(days=6):
                raise ValueError('SCOPE_EVENT_OUTSIDE_SELECTED_WEEK')
            if item.get('resolved_end_date') and item['resolved_end_date'] != item['resolved_date']:
                raise ValueError('SCOPE_WEEK_MULTIDAY_EVENT_FORBIDDEN')
    elif mode in {'UNTIL_DATE', 'FOREVER'}:
        start = _assert_iso(scope['start'])
        if start.weekday() != 0 or not items or any(_kind(i) != 'create_recurring' for i in items):
            raise ValueError('SCOPE_RECURRING_SHAPE_INVALID')
        end = _assert_iso(scope['end']) if mode == 'UNTIL_DATE' else None
        if end is not None and end < start:
            raise ValueError('SCOPE_END_BEFORE_START')
        for item in items:
            if item.get('resolved_date') != start.isoformat():
                raise ValueError('SCOPE_RECURRING_START_MISMATCH')
            if item.get('resolved_valid_until') != (end.isoformat() if end else None):
                raise ValueError('SCOPE_RECURRING_END_MISMATCH')
    else:
        raise ValueError('SCOPE_INVALID_MODE')


def materialize(raw: dict, mode: str, *, actor_id: int, start: str | None = None,
                end: str | None = None) -> dict:
    """Prepare a new immutable proposal snapshot; never trust the extractor for scope."""
    from copy import deepcopy
    raw = deepcopy(raw)
    if raw.get('server_scope'):
        raise ValueError('Период уже выбран; старые кнопки недействительны')
    items = _items(raw)
    if not items or any(_kind(i) not in CREATE_KINDS for i in items):
        raise ValueError('Разделите добавление событий и другие действия')
    recurring = [_kind(i) == 'create_recurring' for i in items]
    if any(recurring) and not all(recurring):
        raise ValueError('Смешанные разовые и повторяющиеся события нужно импортировать отдельно')
    if raw.get('import_mode') == 'replace' and mode not in {'WEEK', 'ONCE'}:
        raise ValueError('Безопасная замена поддерживает только датированные события или выбранную неделю')
    if mode == 'ONCE':
        if any(recurring):
            raise ValueError('Для расписания по дням недели сначала выберите конкретную неделю')
        if any(not i.get('resolved_date') for i in items):
            raise ValueError('Не все разовые события имеют точную дату')
        for i in items:
            _assert_iso(i['resolved_date'])
    elif mode == 'WEEK':
        if not all(recurring) or not start:
            raise ValueError('Неделя доступна только для расписания по дням недели')
        first = _assert_iso(start)
        if first.weekday() != 0:
            raise ValueError('Начало недели должно приходиться на понедельник')
        last = first + timedelta(days=6)
        expanded = []
        for item in items:
            intent = item['intent']
            weekdays = set(intent.get('weekdays') or [])
            if intent.get('weekday') is not None:
                weekdays.add(intent['weekday'])
            if not weekdays or any(type(day) is not int or not 0 <= day <= 6 for day in weekdays):
                raise ValueError('Неоднозначный день недели')
            for weekday in sorted(weekdays):
                clone = deepcopy(item)
                day = (first + timedelta(days=weekday)).isoformat()
                clone['intent'].update(intent='create_event', weekday=None, weekdays=[],
                                       date_expression=day, valid_until_expression=None)
                clone.update(resolved_date=day, resolved_end_date=None, resolved_valid_until=None,
                             target_type=None, target_id=None, target_before=None, target_summary=None)
                expanded.append(clone)
        if len(expanded) > 80:
            raise ValueError('Слишком много занятий на неделю, разделите пакет')
        if raw.get('proposal_kind') == 'batch':
            raw['items'] = expanded
            raw['source_summary'] = ((raw.get('source_summary') or 'Расписание') +
                                     f' · ТОЛЬКО {first.isoformat()}—{last.isoformat()}')
        else:
            raw = BatchProposalPayload(
                source_type=BatchSourceType.TEXT,
                source_summary=f'ТОЛЬКО {first.isoformat()}—{last.isoformat()}',
                items=[ProposalPayload.model_validate(i) for i in expanded],
                validation_status='NEEDS_CONFIRMATION', import_mode='add',
            ).model_dump(mode='json')
        end = last.isoformat()
        if raw.get('import_mode') == 'replace':
            # A bounded replacement window MUST be known before any commit.
            raw['replacement_scope'] = {'week_scope': {'start': first.isoformat(), 'end': end}}
    elif mode in {'UNTIL_DATE', 'FOREVER'}:
        if not all(recurring) or not start:
            raise ValueError('Регулярный режим доступен только для повторяющихся занятий')
        first = _assert_iso(start)
        if first.weekday() != 0:
            raise ValueError('Начало регулярной серии — понедельник')
        if mode == 'UNTIL_DATE':
            if not end or _assert_iso(end) < first:
                raise ValueError('Укажите дату окончания не раньше начала')
        else:
            end = None
        for item in items:
            item['resolved_date'] = first.isoformat()
            item['resolved_valid_until'] = end
            item['intent']['date_expression'] = first.isoformat()
            item['intent']['valid_until_expression'] = end
    else:
        raise ValueError('Неизвестный срок действия')
    raw['server_scope'] = {
        'origin': 'telegram_callback_v0814', 'mode': mode, 'revision': 1,
        'actor_id': actor_id, 'selected_at': datetime.now(timezone.utc).isoformat(),
        'start': start, 'end': end, 'payload_sha256': _payload_fingerprint(raw),
    }
    validate_scope(raw, actor_id)
    return raw


def selection_text(raw: dict) -> str:
    sc = raw.get('server_scope') or {}
    mode = sc.get('mode')
    if mode == 'ONCE':
        return '✅ Режим: только перечисленные даты. Повторов не будет.'
    if mode == 'WEEK':
        return f'✅ ТОЛЬКО неделя {sc["start"]}—{sc["end"]}. После неё занятия НЕ повторятся.'
    if mode == 'UNTIL_DATE':
        return f'🔁 Повторять с {sc["start"]} до {sc["end"]} включительно.'
    if mode == 'FOREVER':
        return f'⚠️ ПОСТОЯННО: повторять каждую неделю с {sc["start"]} до ручной отмены.'
    return 'Выберите период действия перед подтверждением.'
