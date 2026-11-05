"""Read-only overlap warnings for draft previews. No mutations and no inference."""
from __future__ import annotations
from datetime import date, timedelta
from .notification_rules import overlapping
from .replace_scope import replacement_window


def draft_days(payload, first: date, max_days: int = 14) -> list[date]:
    intent = payload.intent
    if intent.intent.value not in {'create_event', 'create_recurring'}:
        return []
    if payload.resolved_date and intent.intent.value == 'create_event':
        try:
            start = date.fromisoformat(payload.resolved_date)
            end = date.fromisoformat(getattr(payload, "resolved_end_date", None)) if getattr(payload, "resolved_end_date", None) else start
            if end < start:
                return []
            # Warnings are intentionally capped; the full scope is computed separately.
            return [start + timedelta(days=i) for i in range(min(max_days, (end - start).days + 1))]
        except ValueError:
            return []
    if intent.intent.value != 'create_recurring': return []
    weekdays = set(intent.weekdays or ([intent.weekday] if intent.weekday is not None else []))
    if not weekdays: return []
    try:
        requested_start = date.fromisoformat(payload.resolved_date) if payload.resolved_date else first
        start = max(requested_start, first)  # Never report clashes in past occurrences.
        stop = date.fromisoformat(payload.resolved_valid_until) if payload.resolved_valid_until else start + timedelta(days=max_days-1)
    except (ValueError, TypeError):
        return []
    return [day for i in range(max(0, max_days))
            if (day := start + timedelta(days=i)) <= stop and day.weekday() in weekdays]


def replacement_removes_saved(batch, saved, day: date) -> bool:
    """Mirror the category/person/date bounds of batch_replace_scope.

    Returns False on incomplete or ambiguous replacement metadata (safe: warn).
    The exact update is still validated transactionally at confirmation.
    """
    if not batch or getattr(batch, 'import_mode', None) != 'replace':
        return False
    items = getattr(batch, 'items', ())
    if not items:
        return False
    people = {p.intent.person.casefold() for p in items if p.intent.person}
    if len(people) != 1 or getattr(saved, 'person', '').casefold() not in people:
        return False
    from .categories import category_key_for_value
    keys = {category_key_for_value(p.intent.category or p.intent.title) for p in items}
    if getattr(batch, 'category_key', None):
        keys.add(batch.category_key)
    if len(keys) != 1 or category_key_for_value(saved.category_key or saved.category) not in keys:
        return False
    try:
        window = replacement_window(items)
    except (ValueError, TypeError):
        return False
    # Legacy previews may carry a precomputed range even when draft items omit
    # their resolved dates. Runtime commits always derive it from actual items.
    if window is None:
        scope = getattr(batch, 'replacement_scope', None) or {}
        try:
            if scope.get('date_from') and scope.get('date_to'):
                window = (date.fromisoformat(scope['date_from']), date.fromisoformat(scope['date_to']))
        except (ValueError, TypeError):
            return False
    if window:
        first, last = window
        if not first <= day <= last or saved.source_type not in {'event', 'template'}:
            return False
        # saved is a concrete agenda occurrence, already filtered by weekday,
        # parity and validity. Moves/modifications are blocked by replace_plan.
        return True
    # Unbounded replace removes all weekly series but no one-off events.
    return saved.source_type == 'template'



async def conflict_warnings(payloads: list, first: date, reader, max_warnings: int = 6, *, replacement_batch=None) -> list[str]:
    """Compare same-person bounded intervals; source itself never changed."""
    warnings = []
    day_cache = {}
    new_activities = {}
    for p in payloads:
        intent = p.intent
        if not intent.person or not intent.start_time or not intent.end_time:
            continue
        for target in draft_days(p, first):
            if target.isoformat() not in day_cache:
                day_cache[target.isoformat()] = await reader(target)
            for saved in day_cache[target.isoformat()]:
                if replacement_removes_saved(replacement_batch, saved, target):
                    continue
                if saved.person.casefold() != intent.person.casefold(): continue
                if overlapping(intent.start_time, intent.end_time, saved.start_time, saved.end_time):
                    warnings.append(f'{intent.person}, {target.strftime("%d.%m")}: «{intent.title}» пересекается с «{saved.title}» ({saved.start_time}–{saved.end_time})')
            key = (intent.person.casefold(), target)
            for prev in new_activities.get(key, []):
                if overlapping(intent.start_time, intent.end_time, prev.start_time, prev.end_time):
                    warnings.append(f'{intent.person}, {target.strftime("%d.%m")}: «{intent.title}» пересекается с «{prev.title}» в новом черновике')
            new_activities.setdefault(key, []).append(intent)
            if len(warnings) >= max_warnings: return warnings
    return list(dict.fromkeys(warnings))
