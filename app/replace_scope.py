"""Shared, deterministic rules for bounded batch replacement previews and writes.

No I/O here: callers calculate and execute the same candidate set under SQLite.
"""
from __future__ import annotations
from datetime import date, timedelta


def replacement_window(items):
    """Only one-off events define a bounded window; include their final day."""
    spans = []
    for item in items:
        if getattr(getattr(item.intent, 'intent', None), 'value', None) != 'create_event':
            continue
        if not item.resolved_date:
            raise ValueError('Для датированного события нужна дата начала')
        start = date.fromisoformat(item.resolved_date)
        end = date.fromisoformat(item.resolved_end_date) if item.resolved_end_date else start
        if end < start:
            raise ValueError('Дата окончания раньше даты начала')
        spans.append((start, end))
    return (min(a for a, _ in spans), max(b for _, b in spans)) if spans else None


def template_occurrences(template, first: date, last: date):
    """Only dates where this weekly series actually exists."""
    if first > last:
        return []
    if template['valid_from']:
        first = max(first, date.fromisoformat(template['valid_from']))
    if template['valid_until']:
        last = min(last, date.fromisoformat(template['valid_until']))
    if first > last:
        return []
    weekday = int(template['weekday'])
    first += timedelta(days=(weekday - first.weekday()) % 7)
    parity = template['week_parity'] or 'all'
    return [d for d in (first + timedelta(days=i * 7) for i in range((last - first).days // 7 + 1))
            if parity == 'all' or (parity == 'even' and d.isocalendar().week % 2 == 0)
            or (parity == 'odd' and d.isocalendar().week % 2 == 1)]
