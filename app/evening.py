"""Tomorrow briefing. Read-only, respects recipient's person/category filters."""
from __future__ import annotations
from datetime import date, timedelta
from .categories import activity_icon


def format_evening_items(items, tomorrow: date) -> str | None:
    """No redundant message on an empty day. Bound Telegram length."""
    if not items:
        return None
    lines = [f'🌙 Завтра, {tomorrow.strftime("%d.%m.%Y")}:', '']
    for i in items[:12]:
        when = i.start_time or 'в течение дня'
        if i.end_time:
            when += '–' + i.end_time
        lines.append(f'{activity_icon(i.category_key or i.category)} {i.person}: {when} — {i.title[:110]}')
    if len(items) > 12:
        lines.append(f'… ещё {len(items)-12} событий. Откройте «Завтра» для полного списка.')
    return '\n'.join(lines)[:3500]
