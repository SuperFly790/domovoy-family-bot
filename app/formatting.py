from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta

from .agenda import AgendaItem, agenda_for_date, agenda_for_range, recent_changes
from .config import get_settings
from .categories import activity_icon, category_icon, category_label, category_label_with_icon, category_marker, category_visual, is_school_category, is_extra_activity
from .periods import period_progress
from .models import BatchProposalPayload, ProposalPayload

def ru_date(value: str | None) -> str:
    """Russian UI date; ISO strings remain unchanged in storage/callbacks."""
    if not value:
        return "—"
    try:
        return date.fromisoformat(value).strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        return str(value)


WEEKDAYS_RU = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]


def _period_range_text(item: AgendaItem, target: date) -> str:
    start = item.range_start or item.item_date
    end = item.range_end or start
    if start == end:
        return date.fromisoformat(start).strftime("%d.%m.%Y")
    current, total = period_progress(target, start, end)
    return (
        f"{date.fromisoformat(start).strftime('%d.%m')}–"
        f"{date.fromisoformat(end).strftime('%d.%m.%Y')} · день {current} из {total}"
    )


def format_agenda(items: list[AgendaItem], target: date, title: str | None = None) -> str:
    heading = title or f"📅 {WEEKDAYS_RU[target.weekday()]}, {target.strftime('%d.%m.%Y')}"
    if not items:
        return f"{heading}\n\nЗапланированных событий нет."

    period_items = [
        i for i in items
        if (i.category_key or "").casefold() in {"vacation", "school_holiday"}
    ]
    normal_items = [i for i in items if i not in period_items]

    lines = [heading, ""]

    # Shared school holidays created in one proposal have equal range; collapse
    # them visually without changing the two DB rows.
    school_groups: dict[tuple[str | None, str | None], list[AgendaItem]] = defaultdict(list)
    for item in period_items:
        if item.category_key == "school_holiday":
            school_groups[(item.range_start, item.range_end)].append(item)

    emitted_school_ids: set[int] = set()
    for (_start, _end), group in school_groups.items():
        people = " и ".join(sorted({x.person for x in group}))
        sample = group[0]
        lines.append(f"🎒 {people} — каникулы")
        lines.append(f"   {_period_range_text(sample, target)}")
        emitted_school_ids.update(x.source_id for x in group)

    for item in period_items:
        if item.category_key == "school_holiday" and item.source_id in emitted_school_ids:
            continue
        if item.category_key == "vacation":
            lines.append(f"🏖️ {item.person} — отпуск")
            lines.append(f"   {_period_range_text(item, target)}")

    if period_items and normal_items:
        lines += ["", "────────────"]

    groups: dict[str, list[AgendaItem]] = defaultdict(list)
    for i in normal_items:
        groups[i.person].append(i)

    for person, person_items in groups.items():
        lines.append(f"👤 {person}")

        school = [x for x in person_items if is_school_category(x.category_key or x.category)]
        extra = [x for x in person_items if is_extra_activity(x.category_key or x.category)]
        other = [x for x in person_items if x not in school and x not in extra]

        if school:
            lines.append("")
            lines.append("🏫 ШКОЛА")
            for i in school:
                lesson = f"{i.sequence_no}. " if i.sequence_no else ""
                time = i.start_time or ("урок" if i.sequence_no else "—")
                end = f"–{i.end_time}" if i.end_time else ""
                changed = " ⚠️" if i.changed else ""
                location = f" · {i.location}" if i.location else ""
                lines.append(
                    f"{category_marker(i.category)} {lesson}{time}{end} — {i.title}{changed}{location}"
                )

        if extra:
            if school:
                lines += ["", "────────────", "🧩 ДОПОЛНИТЕЛЬНЫЕ ЗАНЯТИЯ"]
            else:
                lines += ["", "🧩 ДОПОЛНИТЕЛЬНЫЕ ЗАНЯТИЯ"]
            for i in extra:
                time = i.start_time or "—"
                end = f"–{i.end_time}" if i.end_time else ""
                changed = " ⚠️" if i.changed else ""
                location = f" · {i.location}" if i.location else ""
                lines.append(
                    f"{activity_icon(i.category_key or i.category)} "
                    f"{time}{end} — {i.title}{changed}{location}"
                )
        if other:
            lines += ["", "📅 ДРУГИЕ СОБЫТИЯ"]
            for i in other:
                end = f"–{i.end_time}" if i.end_time else ""
                loc = f" · {i.location}" if i.location else ""
                lines.append(f"{category_icon(i.category)} {i.start_time or '—'}{end} — {i.title}{loc}")
        lines.append("")
    return "\n".join(lines).rstrip()


async def format_week(start: date, person: str | None = None, *, category_key: str | None = None) -> str:
    end = start + timedelta(days=6)
    data = await agenda_for_range(start, end, person)
    title = f"📅 Неделя {start.strftime('%d.%m')}–{end.strftime('%d.%m.%Y')}"
    if person:
        title += f" · {person}"
    if category_key == 'duty':
        title += ' · только дежурства'
    lines = [title, ""]
    seen_periods: set[tuple[str, int]] = set()
    for offset in range(7):
        d = start + timedelta(days=offset)
        items = data[d.isoformat()]
        if category_key:
            items = [x for x in items if x.category_key == category_key]
        lines.append(f"{WEEKDAYS_RU[d.weekday()]} {d.strftime('%d.%m')}:")
        shown = 0
        for item in items:
            if item.category_key in {"vacation", "school_holiday"}:
                token = (item.source_type, item.source_id)
                if token in seen_periods:
                    continue
                seen_periods.add(token)
                icon = "🏖️" if item.category_key == "vacation" else "🎒"
                label = "отпуск" if item.category_key == "vacation" else "каникулы"
                who = "" if person else f"{item.person}: "
                lines.append(f"  {icon} {who}{label} · {_period_range_text(item, d)}")
                shown += 1
                continue
            changed = " ⚠️" if item.changed else ""
            who = "" if person else f"{item.person}: "
            prefix = f"{item.sequence_no}. " if item.sequence_no else ""
            lines.append(f"  {category_marker(item.category)} {activity_icon(item.category_key or item.category)} {prefix}{item.start_time or '—'} {who}{item.title}{changed}")
            shown += 1
        if shown == 0:
            lines.append("  — ничего")
        lines.append("")
    return "\n".join(lines).rstrip()


def format_proposal(payload: ProposalPayload) -> str:
    i = payload.intent
    action_labels = {
        "create_event": "➕ Добавить событие",
        "create_recurring": "🔁 Добавить расписание",
        "cancel_event": "❌ Отменить событие",
        "reschedule_event": "↔️ Перенести событие",
        "clear_schedule": "🧹 Очистить расписание",
        "edit_schedule_item": "✏️ Изменить занятие",
        "add_holiday": "🏖 Добавить период",
    }
    lines = ["🧠 Я понял так:", ""]
    lines += [
        f"Действие: {action_labels.get(i.intent.value, i.intent.value)}",
        f"Кто: {i.person or '—'}",
        f"Категория: {category_label_with_icon(i.category) if i.category else '📅 Всё расписание'}",
    ]
    if i.intent.value == "edit_schedule_item":
        lines.append(f"Найти: {i.original_reference or '—'}")
        if i.title:
            lines.append(f"Новое название: {i.title}")
    elif i.intent.value != "clear_schedule":
        lines.append(f"Событие: {i.title or '—'}")
    if i.intent.value == "create_recurring":
        days = i.weekdays or ([i.weekday] if i.weekday is not None else [])
        if days:
            lines.append("Дни: " + ", ".join(WEEKDAYS_RU[d][:2] for d in days))
        if payload.resolved_date:
            lines.append(f"Начало: {ru_date(payload.resolved_date)}")
        if payload.resolved_valid_until:
            lines.append(f"До: {ru_date(payload.resolved_valid_until)}")
        else:
            lines.append("⚠️ Период: бессрочно, каждую неделю до отмены")
        if not payload.resolved_date:
            lines.append("Начало: с текущего дня при подтверждении (для BMX)")
    else:
        if i.intent.value == "clear_schedule":
            lines.append(f"Начиная с: {ru_date(payload.resolved_date) if payload.resolved_date else 'сегодня'}")
            if payload.resolved_end_date:
                lines.append(f"До: {ru_date(payload.resolved_end_date)}")
            else:
                lines.append("Объём: всё будущее расписание в выбранной категории")
        else:
            lines.append(f"Дата: {ru_date(payload.resolved_date or i.date_expression)}")
            if payload.resolved_end_date:
                lines.append(f"Окончание/новая дата: {ru_date(payload.resolved_end_date)}")
    if i.sequence_no:
        lines.append(f"Номер урока: {i.sequence_no}")
    if i.start_time:
        lines.append(f"Время: {i.start_time}" + (f"–{i.end_time}" if i.end_time else ""))
    if i.location:
        lines.append(f"Место: {i.location}")
    if i.intent.value in {'reschedule_event','cancel_event'} and payload.target_before:
        before = payload.target_before
        start, end = before.get('start_time'), before.get('end_time')
        # A recurring occurrence can have manual per-date time overrides.
        # Show the effective clock that build_proposal uses, not template base.
        override = before.get('override') or {}
        if override.get('action') == 'modify':
            if override.get('new_start_time') is not None:
                start = override['new_start_time'] or None
            if override.get('new_end_time') is not None:
                end = override['new_end_time'] or None
        lines.append(f"Цель: {payload.target_type} #{payload.target_id}")
        lines.append(f"БЫЛО: {start or '—'}" + (f"–{end}" if end else ""))
        if i.intent.value == 'reschedule_event':
            new_start = i.start_time or start
            new_end = i.end_time or end
            lines.append(f"СТАНЕТ: {new_start or '—'}" + (f"–{new_end}" if new_end else ""))
        else:
            lines.append('СТАНЕТ: отменено')
        lines.append('Объём: одно занятие; Europe/Moscow')
    lines.append(f"Проверка: {payload.validation_status}")
    if payload.validation_notes:
        lines.append("Причины: " + "; ".join(payload.validation_notes))
    return "\n".join(lines)


def format_batch_proposal(payload: BatchProposalPayload, max_lines: int = 40) -> str:
    if not payload.items:
        lines = ["📚 В документе не удалось выделить календарные записи."]
        if payload.validation_notes:
            lines.append("Причина: " + "; ".join(payload.validation_notes[:4]))
        return "\n".join(lines)

    categories = {(x.intent.category or "").casefold() for x in payload.items}
    school_batch = categories <= {"школа", "school", ""} and any(
        (x.intent.sequence_no is not None) for x in payload.items
    )

    if school_batch:
        people = sorted({x.intent.person for x in payload.items if x.intent.person})
        who = people[0] if len(people) == 1 else " / ".join(people) if people else "?"
        lines = [f"🏫 Расписание: {who}", f"Нашёл {len(payload.items)} уроков.", ""]

        grouped: dict[str, list[ProposalPayload]] = defaultdict(list)
        group_order: list[str] = []
        for item in payload.items:
            i = item.intent
            if item.resolved_date:
                key = item.resolved_date
            else:
                days = i.weekdays or ([i.weekday] if i.weekday is not None else [])
                key = f"weekday:{days[0]}" if days else "weekday:?"
            if key not in grouped:
                group_order.append(key)
            grouped[key].append(item)

        shown = 0
        for key in group_order:
            group = grouped[key]
            if key.startswith("weekday:"):
                raw = key.split(":", 1)[1]
                heading = WEEKDAYS_RU[int(raw)] if raw.isdigit() else "День не определён"
            else:
                d = date.fromisoformat(key)
                heading = f"{WEEKDAYS_RU[d.weekday()]}, {d.strftime('%d.%m')}"
            lines.append(f"{heading}:")
            for item in sorted(group, key=lambda x: (x.intent.sequence_no or 99, x.intent.start_time or "")):
                if shown >= max_lines:
                    break
                i = item.intent
                seq = f"{i.sequence_no}. " if i.sequence_no else "• "
                time = i.start_time or "—"
                if i.end_time:
                    time += f"–{i.end_time}"
                uncertain = " ⚠️" if i.source_confidence is not None and i.source_confidence < get_settings().low_confidence_threshold else ""
                lines.append(f"🔵 {seq}{time} — {i.title or 'Урок'}{uncertain}")
                shown += 1
            lines.append("")
            if shown >= max_lines:
                break
        if len(payload.items) > shown:
            lines.append(f"… ещё {len(payload.items) - shown} записей")
        if payload.validation_notes:
            relevant = [x for x in payload.validation_notes if "требуют уточнения" in x.casefold() or "не удалось" in x.casefold() or "низкая уверенность" in x.casefold()]
            if relevant:
                lines.append("⚠️ " + "; ".join(relevant[:3]))
        if payload.import_mode:
            lines.append("Режим: " + ("♻️ Заменить существующее" if payload.import_mode == "replace" else "➕ Добавить к существующему"))
        if payload.impact_summary:
            lines.append("⚠️ " + payload.impact_summary)
        if payload.validation_status in {"SAFE", "NEEDS_CONFIRMATION"}:
            lines.append("Категория: 🏫 Школа. Ничего ещё не записано — сначала подтвердите.")
        else:
            lines.append("⚠️ Перед добавлением нужно уточнение; ничего не записано.")
        return "\n".join(lines).rstrip()

    lines = ["🗓 Я разобрал источник как расписание.", f"Найдено записей: {len(payload.items)}", ""]
    if payload.source_summary:
        lines.insert(1, payload.source_summary.strip())
    for idx, item in enumerate(payload.items[:max_lines], 1):
        i = item.intent
        who = i.person or "?"
        if i.intent.value == "create_recurring":
            days = i.weekdays or ([i.weekday] if i.weekday is not None else [])
            day = "/".join(WEEKDAYS_RU[d][:2] for d in days) if days else "?"
            when = f"{day} · {i.start_time or 'время ?'}"
            if i.end_time:
                when += f"–{i.end_time}"
            if not item.resolved_valid_until:
                when += " · ⚠️ бессрочно"
        else:
            when = " · ".join(x for x in [ru_date(item.resolved_date or i.date_expression), i.start_time] if x) or "дата ?"
        uncertain = " ⚠️" if i.source_confidence is not None and i.source_confidence < get_settings().low_confidence_threshold else ""
        lines.append(f"{idx}. {category_marker(i.category)} {activity_icon(i.category)} {who} · {when} · {i.title or i.category or 'Событие'}{uncertain}")
        if item.validation_status in {"AMBIGUOUS", "CONFLICT", "REJECT"}:
            reason = "; ".join(item.validation_notes) or i.ambiguity_reason or "Неоднозначная запись"
            lines.append(f"   ❓ {reason[:250]}")
    if len(payload.items) > max_lines:
        lines.append(f"… ещё {len(payload.items) - max_lines} записей")
    if payload.validation_notes:
        lines += ["", "⚠️ " + "; ".join(payload.validation_notes[:4])]
    if any(i.intent.source_confidence is not None and i.intent.source_confidence < get_settings().low_confidence_threshold for i in payload.items):
        lines += ["", "⚠️ Строки с символом ⚠️ распознаны менее уверенно — проверьте их перед подтверждением."]
    lines += ["", "Ничего ещё не записано." if payload.validation_status in {"SAFE", "NEEDS_CONFIRMATION"} else "Нужно уточнение перед записью."]
    return "\n".join(lines)


def _change_line(change: dict) -> str:
    try:
        before = json.loads(change.get("before_json") or "{}")
    except Exception:
        before = {}
    try:
        after = json.loads(change.get("after_json") or "{}")
    except Exception:
        after = {}
    action = change.get("action") or "change"
    person = after.get("person") or before.get("person")
    title = after.get("title") or before.get("title") or after.get("name") or before.get("name") or change.get("entity_type")
    category = after.get("category_key") or after.get("category") or before.get("category_key") or before.get("category")
    prefix = ("🧩 " if is_extra_activity(category) else "") + (f"{person}: " if person else "")
    if action == "move":
        old_date = before.get("date") or before.get("event_date") or before.get("original_date")
        new_date = after.get("new_date") or after.get("date") or after.get("event_date")
        old_time = before.get("start_time") or before.get("time")
        new_time = after.get("new_time") or after.get("start_time") or after.get("time")
        left = " ".join(x for x in [old_date, old_time] if x)
        right = " ".join(x for x in [new_date, new_time] if x)
        return f"• {prefix}{title}: {left or 'раньше'} → {right or 'новое время'}"
    if action == "cancel":
        when = before.get("date") or before.get("event_date") or after.get("original_date") or ""
        return f"• {prefix}{title}: отменено" + (f" ({when})" if when else "")
    if action == "create":
        when = after.get("date") or after.get("valid_from") or ""
        return f"• {prefix}{title}: добавлено" + (f" ({when})" if when else "")
    return f"• {prefix}{title}: {action}"


def format_change_rows(changes: list[dict]) -> str:
    if not changes:
        return "Изменений нет."
    return "\n".join(_change_line(ch) for ch in changes[:20])


async def format_changes(hours: int = 24) -> str:
    changes = await recent_changes(hours)
    if not changes:
        return f"🔄 За последние {hours} ч изменений нет."
    lines = [f"🔄 Изменения за последние {hours} ч:", ""]
    lines.append(format_change_rows(changes))
    return "\n".join(lines)


async def build_morning_digest(target: date) -> str:
    settings = get_settings()
    items = await agenda_for_date(target)
    text = format_agenda(items, target, title=f"☀️ План на сегодня — {WEEKDAYS_RU[target.weekday()]}, {target.strftime('%d.%m.%Y')}")
    text += "\n\n" + await format_changes(settings.digest_lookback_hours)
    tomorrow = target + timedelta(days=1)
    tomorrow_items = await agenda_for_date(tomorrow)
    if tomorrow_items:
        text += "\n\n📌 Важно завтра:\n"
        for item in tomorrow_items[:8]:
            label = f"урок {item.sequence_no}" if item.sequence_no else (item.start_time or "—")
            text += f"• {item.person}: {label} — {item.title}\n"
    return text.rstrip()

