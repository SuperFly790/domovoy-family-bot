from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
from types import SimpleNamespace
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup

from . import __version__
from .agenda import agenda_for_date, holidays_after, next_activity, periods_after
from .ai import (
    answer_general_question,
    extract_intent,
    interpret_message,
    extract_records_from_source,
    naturalize_facts,
    ollama_ready,
    provider_ready,
    refine_draft,
    transcribe_visual_source,
)
from .categories import CATEGORY_UI, category_key_for_value, category_label, category_label_with_icon, list_categories, seed_categories
from .config import get_settings
from .access_policy import family_member_allowed, shared_feature_allowed, proposal_action_allowed
from .menu import MAIN_KB
from .manual_time_picker import normalize_time_choice, describe_time_choice, validate_time_choice
from .ai_providers import get_runtime_provider_name, provider_status, switch_runtime_provider, reset_runtime_provider
from . import ai_edit_v0811 as ai_edit
from .db import (
    add_person,
    connection,
    cancel_proposal_atomic,
    claim_digest_for_send,
    clear_conversation_draft,
    clear_conversation_draft_if_current,
    replace_conversation_draft_if_current,
    clear_conversation_state,
    clear_explicit_context,
    create_proposal,
    digest_recipients,
    get_conversation_draft,
    get_conversation_state,
    get_ai_usage_summary,
    create_manual_edit_session,
    get_manual_edit_session,
    set_manual_edit_pending,
    set_manual_time_picker_state,
    set_manual_edit_status,
    manual_target_snapshot,
    apply_manual_edit_atomic,
    backfill_category_keys,
    expire_wizards,
    get_people,
    get_people_records,
    get_person_bmx_group,
    set_person_bmx_group,
    skip_person_bmx_group,
    person_id as db_person_id,
    get_proposal,
    get_user,
    create_wizard_session,
    get_wizard_session,
    update_wizard_session,
    close_wizard_by_proposal,
    wizard_by_proposal,
    infer_person_for_activity,
    init_db,
    insert_inbox,
    recent_user_messages,
    link_user_to_person,
    mark_digest_failed,
    mark_digest_sent,
    person_name_by_id,
    seed_allowed_users,
    seed_default_people,
    set_conversation_draft,
    set_conversation_state,
    set_explicit_context,
)
from .domain import apply_proposal_atomic, batch_replace_impact, build_batch_proposal, build_proposal, resolve_date_expression
from .docling_bridge import docling_available, extract_with_docling
from .formatting import build_morning_digest, format_agenda, format_batch_proposal, format_changes, format_proposal, format_week, ru_date
from .media import cleanup_old_attachments, load_document, render_pdf_visual_fallback
from .duty_safety import text_safety_issue, is_duty_text, named_people, proposal_issue
from .duty_batch import DutyBatchError, looks_like_duty_batch, parse_duty_batch
from .intent_router import fast_clear_intent, fast_edit_intent, fast_mutation_intent, fast_period_intent, fast_query_intent, fast_single_event_intent, find_person_in_text
from .models import BatchExtraction, BatchProposalPayload, BatchSourceType, ExtractedIntent, IntentType, ProposalPayload, MessagePlan
from .periods import inclusive_days, parse_period_range
from .policy import ActionOrigin, GateDecision, gate_batch, gate_intent
from .schedule_parser import parse_school_timetable_text
from .weekly_schedule import reconstruct_weekly_schedule, missing_source_intervals
from .schedule_scope import (is_creation as scope_is_creation, has_recurring as scope_has_recurring,
                             monday_for as scope_monday, parse_user_end as scope_end,
                             materialize as scope_materialize, selection_text as scope_text,
                             _payload_fingerprint as scope_fingerprint)
from .group_schedule import (_person_mentions, looks_like_multigroup, looks_like_unclassified_multigroup, looks_like_replace_multigroup, requested_owner, select_slots, analyze_group_schedule,
                             ai_source_text, verify_ai_records, ai_record_key,
                             has_calendar_bounds, group_calendar_bound_issues, grounded_records_from_slots, MAX_GROUP_SOURCE_CHARS)
from .usage import format_usage_report
from .conflicts import conflict_warnings
from .reminder_actions import delivery_id, due_snoozes, clear_delivered_snooze
from .evening import format_evening_items
from .notification_ui import router as notification_settings_router
from .homeweather import weather_text, weather_due, weather_retry_remaining
from .voice_stt import STTUnavailable, stt_enabled, limits as stt_limits, transcribe_bytes
from .notifications import (
    build_user_digest,
    claim_notification,
    cleanup_notification_deliveries,
    due_digest_users,
    due_reminders_for_user,
    due_period_notifications_for_user,
    period_notification_text,
    ensure_notification_schema,
    get_notification_preferences,
    mark_notification_failed,
    mark_notification_sent,
    notification_users,
    set_notification_pref,
    weather_pending_users,
    due_evening_users,
    recipient_is_quiet,
    filtered_agenda_for_user,
    recent_audit_rows,
    read_change_cursor,
    advance_change_cursor,
    change_delivery_status,
    change_delivery_is_exhausted,
    change_matches_preferences,
    user_people_set,
    user_category_map,
    reminder_text,
    should_notify_change,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("domovoy")
# Keep HTTP library URLs/parameters out of routine production logs.
logging.getLogger("httpx").setLevel(logging.WARNING)
settings = get_settings()
router = Router()

def authorized(user_id: int | None) -> bool:
    return family_member_allowed(user_id, settings)


async def silent_deny(message: Message) -> bool:
    uid = message.from_user.id if message.from_user else None
    if message.chat.type != "private" and not settings.allow_group_chats:
        log.warning("Denied non-private chat_id=%s type=%s", message.chat.id, message.chat.type)
        return True
    if not authorized(uid):
        log.warning("Denied Telegram user_id=%s", uid)
        return True
    return False


def final_confirm_keyboard(proposal_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Подтвердить запись", callback_data=f"proposal:confirm:{proposal_id}"),
        InlineKeyboardButton(text="❌ Отмена", callback_data=f"proposal:cancel:{proposal_id}"),
    ]])


def scope_keyboard(proposal_id: int, raw: dict) -> InlineKeyboardMarkup:
    if scope_has_recurring(raw):
        rows = [[InlineKeyboardButton(text='📅 На одну неделю', callback_data=f'scope:{proposal_id}:week')]]
        if raw.get('import_mode') != 'replace':
            rows.append([InlineKeyboardButton(text='🔁 Регулярно до даты', callback_data=f'scope:{proposal_id}:until')])
            rows.append([InlineKeyboardButton(text='♾ Постоянно, до отмены', callback_data=f'scope:{proposal_id}:forever')])
    else:
        rows = [[InlineKeyboardButton(text='📍 Только эти даты (один раз)', callback_data=f'scope:{proposal_id}:once')]]
    rows.append([InlineKeyboardButton(text='❌ Отмена', callback_data=f'proposal:cancel:{proposal_id}')])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_keyboard(proposal_id: int, payload=None, *, scope_confirmed: bool = False) -> InlineKeyboardMarkup:
    if scope_confirmed:
        return final_confirm_keyboard(proposal_id)
    if payload is None:
        # A forgotten caller cannot accidentally emit a commit button.
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text='❌ Отмена', callback_data=f'proposal:cancel:{proposal_id}')]])
    raw = payload.model_dump(mode='json') if hasattr(payload, 'model_dump') else payload
    return scope_keyboard(proposal_id, raw) if scope_is_creation(raw) else final_confirm_keyboard(proposal_id)


async def import_person_keyboard(session_id: int) -> InlineKeyboardMarkup:
    people = await get_people_records()
    rows: list[list[InlineKeyboardButton]] = [[InlineKeyboardButton(text="👨‍👩‍👧‍👦 Общее событие",callback_data=f"imp:{session_id}:gf:all")]]
    buttons = [
        InlineKeyboardButton(
            text=("👨‍👩‍👧‍👦 " if p["name"].casefold() == "семья" else "👤 ") + p["name"],
            callback_data=f"imp:{session_id}:p:{p['id']}",
        )
        for p in people
    ]
    for i in range(0, len(buttons), 2):
        rows.append(buttons[i:i+2])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data=f"imp:{session_id}:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def import_category_keyboard(session_id: int) -> InlineKeyboardMarkup:
    keys = ["school", "school_holiday", "duty", "bmx", "dance", "sport", "english", "vacation", "family", "other"]
    rows: list[list[InlineKeyboardButton]] = []
    buttons = [
        InlineKeyboardButton(
            text=f"{CATEGORY_UI[k][0]} {CATEGORY_UI[k][1]}",
            callback_data=f"imp:{session_id}:c:{k}",
        )
        for k in keys
    ]
    for i in range(0, len(buttons), 2):
        rows.append(buttons[i:i+2])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data=f"imp:{session_id}:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def holiday_import_person_keyboard(session_id: int) -> InlineKeyboardMarkup:
    people = await get_people_records()
    children = [
        p for p in people
        if p.get("kind") == "child"
    ]
    rows: list[list[InlineKeyboardButton]] = []
    names = {str(p["name"]).casefold() for p in children}
    if len(children) > 1:
        rows.append([
            InlineKeyboardButton(
                text="🎒 Все дети",
                callback_data=f"imp:{session_id}:hp:both",
            )
        ])
    buttons = [
        InlineKeyboardButton(
            text=f"🎒 {p['name']}",
            callback_data=f"imp:{session_id}:hp:{p['id']}",
        )
        for p in children
    ]
    for i in range(0, len(buttons), 2):
        rows.append(buttons[i:i+2])
    rows.append([
        InlineKeyboardButton(text="❌ Отмена", callback_data=f"imp:{session_id}:cancel")
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def vacation_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Внести вручную", callback_data="vacation:add")],
        [InlineKeyboardButton(text="✏️ Изменить / удалить отпуск", callback_data="vacation:edit")],
        [InlineKeyboardButton(text="📷 Внести из фото/PDF", callback_data="vacation:photo")],
        [InlineKeyboardButton(text="📋 Показать отпуска", callback_data="vacation:list")],
        [InlineKeyboardButton(text="❌ Закрыть", callback_data="vacation:close")],
    ])


def holiday_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Внести вручную", callback_data="holiday:add")],
        [InlineKeyboardButton(text="✏️ Изменить / удалить каникулы", callback_data="holiday:edit")],
        [InlineKeyboardButton(text="📷 Внести из фото/PDF", callback_data="holiday:photo")],
        [InlineKeyboardButton(text="📋 Показать каникулы", callback_data="holiday:list")],
        [InlineKeyboardButton(text="❌ Закрыть", callback_data="holiday:close")],
    ])


def period_edit_list_keyboard(rows: list[dict], kind: str) -> InlineKeyboardMarkup:
    """Select the exact active period, without browsing weeks or mutating data."""
    if kind not in {'vacation', 'school_holiday'}:
        raise ValueError('Unsupported period category')
    icon = '🏖️' if kind == 'vacation' else '🎒'
    buttons = []
    for record in rows[:30]:
        start = ru_date(str(record['event_date']))
        end = ru_date(str(record.get('end_date') or record['event_date']))
        label = f"{icon} {record['person']}: {start} — {end}"
        buttons.append([InlineKeyboardButton(text=label[:64], callback_data=f"period:edit_item:{kind}:{int(record['id'])}")])
    buttons.append([InlineKeyboardButton(text='⬅️ Назад', callback_data=('vacation:list' if kind == 'vacation' else 'holiday:list'))])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def import_mode_keyboard(session_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="➕ Добавить", callback_data=f"imp:{session_id}:m:add"),
            InlineKeyboardButton(text="♻️ Заменить", callback_data=f"imp:{session_id}:m:replace"),
        ],
        [InlineKeyboardButton(text="❌ Отмена", callback_data=f"imp:{session_id}:cancel")],
    ])


def manual_edit_root_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📅 Расписание", callback_data="medit:start")],
        [InlineKeyboardButton(text="❌ Закрыть", callback_data="medit:close")],
    ])


async def manual_edit_person_keyboard() -> InlineKeyboardMarkup:
    people = await get_people_records()
    buttons = [
        InlineKeyboardButton(
            text=("👨‍👩‍👧‍👦 " if p["name"].casefold() == "семья" else "👤 ") + p["name"],
            callback_data=f"medit:p:{p['id']}",
        )
        for p in people
    ]
    rows = [buttons[i:i+2] for i in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton(text="❌ Закрыть", callback_data="medit:close")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def manual_edit_days_keyboard(person_id_value: int, start: date) -> InlineKeyboardMarkup:
    person = await person_name_by_id(person_id_value)
    if not person:
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Не найдено", callback_data="noop")]])
    rows: list[list[InlineKeyboardButton]] = []
    weekdays = ["Пн","Вт","Ср","Чт","Пт","Сб","Вс"]
    pair: list[InlineKeyboardButton] = []
    for offset in range(7):
        d = start + timedelta(days=offset)
        count = len(await agenda_for_date(d, person))
        pair.append(
            InlineKeyboardButton(
                text=f"{weekdays[d.weekday()]} {d.strftime('%d.%m')} · {count}",
                callback_data=f"medit:d:{person_id_value}:{d.strftime('%Y%m%d')}",
            )
        )
        if len(pair) == 2:
            rows.append(pair); pair = []
    if pair:
        rows.append(pair)
    prev_start = (start - timedelta(days=7)).strftime("%Y%m%d")
    next_start = (start + timedelta(days=7)).strftime("%Y%m%d")
    rows.append([
        InlineKeyboardButton(text="⬅️ 7 дней", callback_data=f"medit:days:{person_id_value}:{prev_start}"),
        InlineKeyboardButton(text="➡️ 7 дней", callback_data=f"medit:days:{person_id_value}:{next_start}"),
    ])
    rows.append([InlineKeyboardButton(text="👥 Другой человек", callback_data="medit:start")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def manual_edit_items_keyboard(person_id_value: int, target: date) -> InlineKeyboardMarkup:
    person = await person_name_by_id(person_id_value)
    if not person:
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Не найдено", callback_data="noop")]])
    items = await agenda_for_date(target, person)
    rows: list[list[InlineKeyboardButton]] = []
    for idx, item in enumerate(items[:30], start=1):
        short = item.title if len(item.title) <= 28 else item.title[:27] + "…"
        icon = category_label_with_icon(item.category).split(" ", 1)[0]
        st = item.start_time or "—"
        typ = "e" if item.source_type == "event" else "t"
        # A moved occurrence must retain the *original* date of its override.
        # Callback <=64 bytes and generated only for entries visible in the agenda.
        origin = f":{item.original_date.replace('-', '')}" if typ == "t" and item.original_date else ""
        rows.append([
            InlineKeyboardButton(
                text=f"{idx}. {icon} {st} {short}",
                callback_data=f"medit:i:{person_id_value}:{target.strftime('%Y%m%d')}:{typ}:{item.source_id}{origin}",
            )
        ])
    rows.append([InlineKeyboardButton(text="⬅️ К выбору дня", callback_data=f"medit:days:{person_id_value}:{target.strftime('%Y%m%d')}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def manual_edit_action_keyboard(session_id: int, is_template: bool, is_period: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="✏️ Название", callback_data=f"medit:a:{session_id}:title"),
            InlineKeyboardButton(text="🕐 Время", callback_data=f"medit:a:{session_id}:time"),
        ],
        [
            InlineKeyboardButton(text="📍 Место", callback_data=f"medit:a:{session_id}:location"),
            InlineKeyboardButton(text="🏷 Категория", callback_data=f"medit:a:{session_id}:category"),
        ],
    ]
    if is_period:
        rows.append([InlineKeyboardButton(text="📅 Изменить период", callback_data=f"medit:a:{session_id}:period")])
        rows.append([InlineKeyboardButton(text="🗑 Удалить весь период", callback_data=f"medit:a:{session_id}:delete")])
    else:
        rows.append([InlineKeyboardButton(text="🗑 Удалить этот день", callback_data=f"medit:a:{session_id}:delete")])
    if is_template:
        rows.append([InlineKeyboardButton(text="🧹 Удалить всю серию", callback_data=f"medit:a:{session_id}:series")])
    rows.append([InlineKeyboardButton(text="❌ Закрыть правку", callback_data=f"medit:a:{session_id}:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def manual_time_picker_keyboard(session_id: int, start: str | None, end: str | None) -> InlineKeyboardMarkup:
    """Telegram has no native time wheel; offer an inline hour/minute picker."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🟢 Начало: {start or '—'}", callback_data=f"medit:t:{session_id}:hour:s")],
        [InlineKeyboardButton(text=f"🔵 Окончание: {end or '—'}", callback_data=f"medit:t:{session_id}:hour:e")],
        [InlineKeyboardButton(text="✅ Только начало (без окончания)", callback_data=f"medit:t:{session_id}:noend")],
        [InlineKeyboardButton(text="🧹 Убрать всё время", callback_data=f"medit:t:{session_id}:clear")],
        [InlineKeyboardButton(text="➡️ Проверить изменение", callback_data=f"medit:t:{session_id}:preview")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data=f"medit:a:{session_id}:cancel")],
    ])


def manual_time_hours_keyboard(session_id: int, role: str) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=f"{hour:02d}", callback_data=f"medit:t:{session_id}:minutes:{role}:{hour}:0")
             for hour in range(start, start + 4)] for start in range(0, 24, 4)]
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"medit:t:{session_id}:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def manual_time_minutes_keyboard(session_id: int, role: str, hour: int, page: int) -> InlineKeyboardMarkup:
    lo = page * 30
    rows = [[InlineKeyboardButton(text=f"{minute:02d}", callback_data=f"medit:t:{session_id}:set:{role}:{hour}:{minute}")
             for minute in range(i, i + 5)] for i in range(lo, lo + 30, 5)]
    rows.append([
        InlineKeyboardButton(text="00–29" if page == 1 else "30–59", callback_data=f"medit:t:{session_id}:minutes:{role}:{hour}:{1-page}"),
        InlineKeyboardButton(text="⬅️ К часам", callback_data=f"medit:t:{session_id}:hour:{role}"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def show_manual_time_picker(message: Message, session_id: int, start: str | None, end: str | None) -> None:
    await message.edit_text(
        "🕐 Правка времени\n\n" + describe_time_choice(start, end)
        + "\n\nСначала выберите начало, затем при необходимости окончание. "
          "Часы и минуты выбираются цифрами на экране. "
          "Можно сохранить только время начала.",
        reply_markup=manual_time_picker_keyboard(session_id, start, end),
    )


def manual_edit_category_keyboard(session_id: int) -> InlineKeyboardMarkup:
    keys = ["school","duty","bmx","dance","sport","english","family","other"]
    rows: list[list[InlineKeyboardButton]] = []
    buttons = [
        InlineKeyboardButton(
            text=f"{CATEGORY_UI[k][0]} {CATEGORY_UI[k][1]}",
            callback_data=f"medit:cat:{session_id}:{k}",
        )
        for k in keys
    ]
    for i in range(0, len(buttons), 2):
        rows.append(buttons[i:i+2])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data=f"medit:a:{session_id}:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def manual_edit_confirm_keyboard(session_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Применить", callback_data=f"medit:apply:{session_id}"),
        InlineKeyboardButton(text="❌ Отмена", callback_data=f"medit:a:{session_id}:cancel"),
    ]])


def manual_delete_confirm_keyboard(session_id: int, series: bool = False) -> InlineKeyboardMarkup:
    mode = "series" if series else "occ"
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="🔴 Да, удалить" if not series else "🔴 Да, удалить всю серию",
            callback_data=f"medit:del:{session_id}:{mode}",
        ),
        InlineKeyboardButton(text="❌ Нет", callback_data=f"medit:a:{session_id}:cancel"),
    ]])


def _manual_snapshot_text(snapshot: dict, target_date: str) -> str:
    return (
        f"{category_label_with_icon(snapshot.get('category'))} · {snapshot.get('person_name') or '—'}\n"
        f"📅 {ru_date(snapshot.get('event_date') or target_date)}"
        + (f" — {ru_date(snapshot.get('end_date'))}" if snapshot.get("end_date") and snapshot.get("end_date") != snapshot.get("event_date") else "")
        + "\n"
        + f"📝 {snapshot.get('title') or '—'}\n"
        f"🕐 {snapshot.get('start_time') or '—'}"
        + (f"–{snapshot.get('end_time')}" if snapshot.get("end_time") else "")
        + (f"\n📍 {snapshot.get('location')}" if snapshot.get("location") else "")
    )


async def family_keyboard() -> InlineKeyboardMarkup:
    people = await get_people_records()
    rows = [[InlineKeyboardButton(text=p["name"], callback_data=f"person:view:{p['id']}")] for p in people]
    return InlineKeyboardMarkup(inline_keyboard=rows or [[InlineKeyboardButton(text="Пока никого нет", callback_data="noop")]])


def add_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💬 Просто написать", callback_data="quickadd:chat")],
        [InlineKeyboardButton(text="📅 Событие", callback_data="quickadd:event"), InlineKeyboardButton(text="🔁 Регулярное", callback_data="quickadd:recurring")],
        [InlineKeyboardButton(text="🏖️ Отпуск", callback_data="quickadd:vacation"), InlineKeyboardButton(text="🎒 Каникулы", callback_data="quickadd:school_holiday")],
        [InlineKeyboardButton(text="🔄 Изменение", callback_data="quickadd:change")],
        [InlineKeyboardButton(text="📷 Фото/PDF расписания", callback_data="quickadd:import")],
        [InlineKeyboardButton(text="🧹 Очистить расписание", callback_data="quickadd:clear")],
    ])


async def _person_id_by_name(name: str | None) -> int | None:
    if not name:
        return None
    for p in await get_people_records():
        if str(p["name"]).casefold() == str(name).casefold():
            return int(p["id"])
    return None


async def period_person_keyboard(period_kind: str) -> InlineKeyboardMarkup:
    people = await get_people_records()
    rows: list[list[InlineKeyboardButton]] = []
    if period_kind == "vacation":
        adults = [p for p in people if p.get("kind") == "adult"]
        buttons = [
            InlineKeyboardButton(text=f"🏖️ {p['name']}", callback_data=f"period:vac:p:{p['id']}")
            for p in adults
        ]
    else:
        children = [p for p in people if p.get("kind") == "child"]
        buttons = [
            InlineKeyboardButton(text=f"🎒 {p['name']}", callback_data=f"period:school:p:{p['id']}")
            for p in children
        ]
        child_names = {p["name"].casefold() for p in children}
        if len(children) > 1:
            rows.append([InlineKeyboardButton(text="🎒 Все дети", callback_data="period:school:both")])

    for i in range(0, len(buttons), 2):
        rows.append(buttons[i:i+2])
    # No wizard exists at the person-selection screen. Close this UI only.
    rows.append([InlineKeyboardButton(text="❌ Закрыть", callback_data="period:cancel:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _begin_period_wizard(
    message: Message,
    *,
    user_id: int,
    period_kind: str,
    persons: list[str],
) -> None:
    token = secrets.token_hex(8)
    await set_conversation_draft(
        message.chat.id,
        user_id,
        {
            "kind": "period_wizard",
            "period_kind": period_kind,
            "persons": persons,
            "stage": "start",
            "_action_token": token,
        },
    )
    label = "отпуска" if period_kind == "vacation" else "каникул"
    await message.answer(
        f"📅 Введите период {label}.\n\n"
        "Можно сразу диапазоном, например:\n"
        "• с 12 по 25 октября\n"
        "• 12.10.2026 - 25.10.2026\n"
        "• две недели с 3 ноября\n\n"
        "Или сначала только дату начала.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text='❌ Отмена',callback_data=f'period:cancel:{token}')],
        ]),
    )


async def _create_period_proposal_from_dates(
    message: Message,
    *,
    inbox_id: int,
    source_text: str,
    period_kind: str,
    persons: list[str],
    start_iso: str,
    end_iso: str,
) -> None:
    if end_iso < start_iso:
        await message.answer("Дата окончания не может быть раньше даты начала.")
        return
    category = "Отпуск" if period_kind == "vacation" else "Каникулы"
    title = category
    proposals = []
    for person in persons:
        intent = ExtractedIntent(
            intent=IntentType.CREATE_EVENT,
            person=person,
            category=category,
            title=title,
            date_expression=start_iso,
            end_date_expression=end_iso,
        )
        proposals.append(await build_proposal(intent))

    invalid = [p for p in proposals if p.validation_status not in {"SAFE", "NEEDS_CONFIRMATION"}]
    if invalid:
        await message.answer(
            "Не удалось подготовить период:\n\n"
            + "\n".join(format_proposal(p) for p in invalid)
            + "\n\nНичего не записано."
        )
        return

    days = inclusive_days(start_iso, end_iso)
    if len(proposals) == 1:
        payload = proposals[0]
        proposal_id = await create_proposal(
            message.from_user.id, inbox_id, source_text, payload.model_dump(mode="json")
        )
        await clear_conversation_draft(message.chat.id, message.from_user.id)
        await message.answer(
            format_proposal(payload) + f"\nДлительность: {days} календ. дн.",
            reply_markup=confirm_keyboard(proposal_id, payload),
        )
        return

    batch = BatchProposalPayload(
        source_type=BatchSourceType.TEXT,
        source_summary=(
            f"🎒 Каникулы: {' + '.join(persons)} · {start_iso}–{end_iso} · {days} дней"
        ),
        items=proposals,
        validation_status="NEEDS_CONFIRMATION",
        validation_notes=[],
        import_mode="add",
        category_key="school_holiday",
    )
    proposal_id = await create_proposal(
        message.from_user.id, inbox_id, source_text, batch.model_dump(mode="json")
    )
    await clear_conversation_draft(message.chat.id, message.from_user.id)
    await message.answer(format_batch_proposal(batch), reply_markup=confirm_keyboard(proposal_id, batch))


def _format_period_rows(rows: list[dict], label: str) -> str:
    if not rows:
        return f"{label} пока не внесены."
    grouped: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        key = (str(r["event_date"]), str(r["end_date"] or r["event_date"]))
        grouped.setdefault(key, []).append(r)
    lines = [label + ":"]
    for (start, end), group in grouped.items():
        names = " и ".join(sorted({str(x["person"]) for x in group}))
        lines.append(f"• {names}: {ru_date(start)} — {ru_date(end)}")
    return "\n".join(lines)


async def context_keyboard() -> InlineKeyboardMarkup:
    people = await get_people_records()
    rows: list[list[InlineKeyboardButton]] = []
    if people:
        person_buttons = [
            InlineKeyboardButton(text=p["name"], callback_data=f"context:person:{p['id']}")
            for p in people
        ]
        for i in range(0, len(person_buttons), 2):
            rows.append(person_buttons[i:i + 2])
    rows.append([
        InlineKeyboardButton(text="📚 Следующие файлы: школа", callback_data="context:school"),
        InlineKeyboardButton(text="♻️ Сбросить", callback_data="context:reset"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _explicit_context(state: dict | None) -> dict:
    return dict((state or {}).get("explicit_context") or {})


def _context_summary(state: dict | None) -> str:
    ctx = _explicit_context(state)
    if not ctx:
        return "Контекст не задан."
    parts: list[str] = []
    if ctx.get("person"):
        parts.append(f"👤 {ctx['person']}")
    if ctx.get("date_context"):
        parts.append(f"📅 {ctx['date_context']}")
    if ctx.get("category"):
        parts.append(f"🏷 {ctx['category']}")
    if ctx.get("source_mode") == "school_timetable":
        parts.append("📚 следующие файлы = школьное расписание")
    elif ctx.get("source_mode"):
        parts.append(f"📎 {ctx['source_mode']}")
    if ctx.get("topic"):
        parts.append(f"💬 {ctx['topic']}")
    return "Активный контекст:\n" + "\n".join(parts)


async def _try_handle_explicit_context(message: Message, text_value: str) -> bool:
    """Handle user-controlled context deterministically before the LLM."""
    if not message.from_user:
        return False
    clean = " ".join((text_value or "").casefold().strip().split())
    if not clean:
        return False

    if re.search(r"\b(сбрось|очисти|забудь)\s+(?:весь\s+)?контекст\b", clean) or clean in {"без контекста", "сброс контекста"}:
        await clear_conversation_state(message.chat.id, message.from_user.id)
        await message.answer("♻️ Контекст сброшен.", reply_markup=MAIN_KB)
        return True

    people = await get_people()
    person = find_person_in_text(text_value, people)

    school_files = (
        "следующ" in clean
        and ("файл" in clean or "фото" in clean or "pdf" in clean or "документ" in clean)
        and ("школ" in clean or "урок" in clean or "расписан" in clean)
    )
    if school_files:
        if not person:
            await message.answer("Для кого будут следующие файлы с расписанием?")
            return True
        await set_explicit_context(
            message.chat.id,
            message.from_user.id,
            person=person,
            category="Школа",
            topic="import",
            source_mode="school_timetable",
        )
        state = await get_conversation_state(message.chat.id, message.from_user.id)
        await message.answer(_context_summary(state), reply_markup=MAIN_KB)
        return True

    context_phrase = bool(re.search(
        r"(?:^|\b)(сейчас\s+(?:говорим\s+)?про|дальше\s+про|всё\s+дальше\s+про|все\s+дальше\s+про|"
        r"контекст\s*[:=-]?|считай\s+дальше\s+про)",
        clean,
    ))
    if context_phrase and person:
        await set_explicit_context(message.chat.id, message.from_user.id, person=person)
        state = await get_conversation_state(message.chat.id, message.from_user.id)
        await message.answer(_context_summary(state), reply_markup=MAIN_KB)
        return True

    return False


async def _update_context(message: Message, *, person: str | None = None, target: date | None = None, topic: str | None = None, category: str | None = None) -> None:
    if message.from_user:
        await set_conversation_state(message.chat.id, message.from_user.id, person=person, date_context=target.isoformat() if target else None, topic=topic, category=category)


@router.message(CommandStart())
async def start(message: Message) -> None:
    if await silent_deny(message):
        return
    if not await get_people():
        await message.answer("Состав семьи пока пуст. Нажмите «Семья» или /family и добавьте людей.", reply_markup=MAIN_KB)
        return
    await message.answer(
        f"Домовой v{__version__} запущен. Можно разговаривать обычным языком, присылать фото/скриншоты и PDF с расписаниями. "
        "Я сначала покажу, что распознал, и только после подтверждения запишу изменения.\n\n"
        "Примеры: «Что завтра у выбранного человека?», «BMX по средам и пятницам в 17:00 до конца месяца», "
        "или пришлите PDF с подписью «Это расписание уроков выбранного человека, добавь».\n",
        reply_markup=MAIN_KB,
    )


@router.message(Command("menu"))
@router.message(F.text.casefold().in_({"меню", "главное меню"}))
async def show_main_menu(message: Message) -> None:
    if await silent_deny(message):
        return
    await message.answer(
        "🏠 Главное меню «Домового». Просмотр, добавление и правка доступны всем разрешённым участникам семьи.",
        reply_markup=MAIN_KB,
    )


@router.message(Command("person_add"))
async def person_add(message: Message) -> None:
    if await silent_deny(message):
        return
    if not message.from_user or not shared_feature_allowed(message.from_user.id, settings):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Формат: /person_add Имя")
        return
    await message.answer("Используйте /family — добавление с подтверждением.")
    return
    pid = await add_person(parts[1])
    await message.answer(f"Добавлено: {parts[1]} (id={pid})")


@router.message(Command("me"))
async def me_link(message: Message) -> None:
    if await silent_deny(message):
        return
    if not message.from_user:
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Свяжите Telegram с именем: /me Имя")
        return
    await message.answer("Привязка аккаунта: /family, подтверждает владелец.")
    return
    await link_user_to_person(message.from_user.id, parts[1].strip())
    await message.answer(f"Готово. «Я/у меня» = {parts[1].strip()}.")


@router.message(Command("categories"))
async def categories_cmd(message: Message) -> None:
    if await silent_deny(message):
        return
    rows = await list_categories()
    await message.answer("Категории:\n" + "\n".join(f"• {r['display_name']}" for r in rows))


@router.message(Command("usage"))
async def usage_cmd(message: Message) -> None:
    if await silent_deny(message):
        return
    if not message.from_user or not shared_feature_allowed(message.from_user.id, settings):
        return

    days = 7
    parts = (message.text or "").split()
    if len(parts) >= 2:
        try:
            days = max(1, min(int(parts[1]), 365))
        except ValueError:
            await message.answer("Формат: /usage или /usage 7 или /usage 30")
            return

    summary = await get_ai_usage_summary(days)
    await message.answer(format_usage_report(summary, days))


@router.message(Command("status"))
async def status(message: Message) -> None:
    if await silent_deny(message):
        return
    if not message.from_user or not shared_feature_allowed(message.from_user.id, settings):
        return
    provider_name = await get_runtime_provider_name()
    pstatus = await provider_status(provider_name, live=True)
    await message.answer(
        f"⚙️ Домовой v{__version__}\n"
        f"ИИ: { {'deepseek':'☁️ DeepSeek','gemini':'✨ Gemini','ollama':'🖥 Ollama','off':'⛔ Выключен'}.get(provider_name,provider_name) }\n"
        f"Статус ИИ: {'✅ доступен' if pstatus.reachable else '❌ недоступен'}\n"
        f"Модель: {pstatus.model}\n"
        f"Docling: {'✅ доступен' if docling_available() else '➖ fallback'}\n"
        f"PDF: до {settings.pdf_max_pages} стр.\n"
        f"Фото/PDF batch: до {settings.batch_max_items} записей\n"
        f"Утренняя сводка: {settings.morning_digest_time} ({settings.family_timezone})"
    )


@router.message(Command("regular"))
@router.message(F.text.casefold().in_({"♾ постоянные занятия", "постоянные занятия"}))
async def regular_status(message: Message) -> None:
    uid = message.from_user.id if message.from_user else None
    if await silent_deny(message) or message.chat.type != "private" or message.chat.id != uid:
        return
    from .regular import panel
    text, kb = await panel()
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data.startswith("regular:"))
async def regular_callback(callback: CallbackQuery) -> None:
    from aiogram.exceptions import TelegramBadRequest
    from .regular import panel
    uid = callback.from_user.id
    msg = callback.message
    if not authorized(uid) or not isinstance(msg, Message) or msg.chat.type != "private" or msg.chat.id != uid:
        await callback.answer()
        return
    await callback.answer()
    text, kb = await panel((callback.data or "").partition(":")[2])
    try:
        await msg.edit_text(text, reply_markup=kb)
    except TelegramBadRequest as exc:
        if "message is not modified" not in exc.message.lower():
            raise


@router.message(F.text.casefold() == "сегодня")
async def today(message: Message) -> None:
    if await silent_deny(message): return
    target = datetime.now(ZoneInfo(settings.family_timezone)).date()
    # The top-level Today button is the entire family overview, not an implicit
    # continuation of a person-specific context. Pending drafts are untouched.
    await _update_context(message, target=target, topic="agenda")
    await message.answer(format_agenda(await agenda_for_date(target), target), reply_markup=MAIN_KB)


@router.message(F.text.casefold() == "завтра")
async def tomorrow(message: Message) -> None:
    if await silent_deny(message): return
    target = datetime.now(ZoneInfo(settings.family_timezone)).date() + timedelta(days=1)
    state = await get_conversation_state(message.chat.id, message.from_user.id)
    person = _explicit_context(state).get("person")
    await _update_context(message, person=person, target=target, topic="agenda")
    await message.answer(format_agenda(await agenda_for_date(target, person), target), reply_markup=MAIN_KB)


@router.message(F.text.casefold() == "неделя")
async def week(message: Message) -> None:
    if await silent_deny(message): return
    target = datetime.now(ZoneInfo(settings.family_timezone)).date()
    state = await get_conversation_state(message.chat.id, message.from_user.id)
    person = _explicit_context(state).get("person") or (state.get("last_person") if state else None)
    await _update_context(message, person=person, target=target, topic="week")
    await message.answer(await format_week(target, person), reply_markup=MAIN_KB)


@router.message(F.text.casefold() == "изменения")
async def changes(message: Message) -> None:
    if await silent_deny(message): return
    await _update_context(message, topic="changes")
    await message.answer(await format_changes(settings.digest_lookback_hours), reply_markup=MAIN_KB)


def duty_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить несколько дежурств", callback_data="duty:add")],
        [InlineKeyboardButton(text="🔄 Обновить список", callback_data="duty:list")],
        [InlineKeyboardButton(text="✏️ Исправить существующее", callback_data="duty:edit")],
    ])


async def duty_list_text() -> str:
    """Read-only, indexed one-shot events; no modification of calendar data."""
    today = datetime.now(ZoneInfo(settings.family_timezone)).date()
    until = (today + timedelta(days=45)).isoformat()
    async with connection() as db:
        rows = await (await db.execute(
            """SELECT e.event_date, e.start_time, e.end_time, p.name AS person
               FROM events AS e JOIN people AS p ON p.id=e.person_id
               WHERE e.status='active' AND e.deleted_at IS NULL AND p.active=1
                 AND (e.category_key='duty' OR e.category='Дежурство')
                 AND e.event_date BETWEEN ? AND ?
               ORDER BY e.event_date, e.start_time, p.name LIMIT 51""",
            (today.isoformat(), until),
        )).fetchall()
    lines = ["🩺 Дежурства · ближайшие 45 дней", ""]
    if not rows:
        lines.append("Пока нет записей на этот период.")
    for r in rows[:50]:
        clock = (f" · {r['start_time']}–{r['end_time']}"
                 if r['start_time'] and r['end_time'] else " · без времени")
        lines.append(f"• {ru_date(r['event_date'])} · {r['person']}{clock}")
    if len(rows) > 50:
        lines.append("… Остальные записи можно увидеть в общем расписании.")
    lines += ["", "Добавить несколько дежурств можно одним сообщением с предпросмотром и подтверждением."]
    return "\n".join(lines)


@router.message(Command("duty"))
@router.message(F.text.casefold().in_({"дежурства", "🩺 дежурства"}))
async def duties_menu(message: Message) -> None:
    if await silent_deny(message):
        return
    await message.answer(await duty_list_text(), reply_markup=duty_menu_keyboard())


@router.callback_query(F.data.startswith("duty:"))
async def duty_menu_callback(callback: CallbackQuery) -> None:
    if not authorized(callback.from_user.id) or not callback.message:
        return
    if callback.message.chat.type != 'private' and not settings.allow_group_chats:
        return
    action = (callback.data or '').split(':', 1)[-1]
    if action == 'list':
        await callback.message.answer(await duty_list_text(), reply_markup=duty_menu_keyboard())
    elif action == 'add':
        await callback.message.answer(
            '➕ Пакет дежурств (один человек)\n\n'
            'Отправьте одним сообщением, например:\n'
            'Серёжа дежурства:\n'
            '28.10.2026 08:00–18:00\n'
            '31.10.2026 08:00–18:00\n\n'
            'Если указывать время не нужно, перечислите только даты:\n'
            'Серёжа дежурства: 28.10.2026, 31.10.2026\n\n'
            'Даты показываются в предпросмотре. Всё сохранится только после одного подтверждения. '
            'Суточные дежурства с переходом через полночь пока не поддерживаются.'
        )
    elif action == 'edit':
        await callback.message.answer('Выберите человека и дату для правки дежурства.',
                                      reply_markup=await manual_edit_person_keyboard())
    else:
        await callback.answer('Неизвестная кнопка', show_alert=True)
        return
    await callback.answer()


@router.message(F.text.casefold() == "отпуска")
async def vacations(message: Message) -> None:
    if await silent_deny(message): return
    today = datetime.now(ZoneInfo(settings.family_timezone)).date()
    rows = await periods_after(today, "vacation")
    await _update_context(message, topic="vacations")
    await message.answer(_format_period_rows(rows, "🏖️ Отпуска") + "\n\nЧто сделать?",
                         reply_markup=vacation_menu_keyboard())


@router.message(F.text.casefold() == "каникулы")
async def holidays(message: Message) -> None:
    if await silent_deny(message): return
    today = datetime.now(ZoneInfo(settings.family_timezone)).date()
    rows = await periods_after(today, "school_holiday")
    legacy = await holidays_after(today)
    await _update_context(message, topic="holidays")
    text = _format_period_rows(rows, "🎒 Каникулы")
    if legacy:
        text += "\n\nСтарые глобальные периоды (legacy):\n" + "\n".join(
            f"• {r['name']}: {ru_date(r['start_date'])} — {ru_date(r['end_date'])}" for r in legacy
        )
    text += "\n\nЧто сделать?"
    await message.answer(text, reply_markup=holiday_menu_keyboard())


@router.message(F.text.casefold() == "добавить")
async def add_menu(message: Message) -> None:
    if await silent_deny(message): return
    if await protect_draft_for_switch(message, 'add'):
        return
    await message.answer("Опишите обычным текстом или пришлите фото/PDF. Я сначала покажу preview.", reply_markup=add_keyboard())


@router.message(Command("context"))
async def context_command(message: Message) -> None:
    if await silent_deny(message): return
    if not message.from_user: return
    state = await get_conversation_state(message.chat.id, message.from_user.id)
    await message.answer(_context_summary(state), reply_markup=await context_keyboard())


@router.message(F.text.casefold() == "контекст")
async def context_menu(message: Message) -> None:
    if await silent_deny(message): return
    if not message.from_user:
        return
    state = await get_conversation_state(message.chat.id, message.from_user.id)
    await message.answer(
        _context_summary(state) + "\n\nМожно написать: «Сейчас про выбранного человека», "
        "«Следующие файлы — расписание школы выбранного человека» или «Сбрось контекст».",
        reply_markup=await context_keyboard(),
    )


@router.message(F.text.casefold() == "правка")
async def manual_edit_entry(message: Message) -> None:
    if await silent_deny(message):
        return
    if await protect_draft_for_switch(message, 'manual_edit'):
        return
    await message.answer(
        "✏️ Ручная правка\n\nЗдесь расписание меняется без AI: выбираете человека, день и конкретную запись.",
        reply_markup=manual_edit_root_keyboard(),
    )


@router.message(F.text.casefold() == "помощь")
async def help_msg(message: Message) -> None:
    if await silent_deny(message): return
    await message.answer(
        "Можно говорить естественно:\n"
        "• Что завтра у выбранного человека? → А у другого человека? → А послезавтра?\n"
        "• BMX по средам и пятницам в 17:00 до конца месяца\n"
        "• На следующей неделе английского не будет\n\n"
        "Фото/PDF:\n"
        "• пришлите файл с подписью «Это расписание уроков выбранного человека, распознай и добавь»\n"
        "• я извлеку записи, категории и покажу пакет перед подтверждением.\n\n"
        "♾ Постоянные занятия: /regular — бессрочные и ограниченные по сроку серии.\n\n"
        "Ручная правка:\n"
        "• Правка → Расписание → человек → день → запись\n"
        "• можно изменить название, время, место, категорию или удалить запись; AI для этого не используется.\n\n"
        "Если данных не хватает, я задам уточняющий вопрос вместо догадки."
    )


async def _merge_context(intent: ExtractedIntent, state: dict | None) -> ExtractedIntent:
    if not state:
        return intent

    explicit = _explicit_context(state)
    updates: dict = {}
    query_intents = {
        IntentType.QUERY_AGENDA,
        IntentType.QUERY_WEEK,
        IntentType.QUERY_HOLIDAYS,
        IntentType.QUERY_NEXT_ACTIVITY,
        IntentType.QUERY_CHANGES,
        IntentType.QUERY_HISTORY,
    }
    mutation_intents = {
        IntentType.CREATE_EVENT,
        IntentType.CREATE_RECURRING,
        IntentType.CANCEL_EVENT,
        IntentType.RESCHEDULE_EVENT,
        IntentType.ADD_HOLIDAY,
        IntentType.CLEAR_SCHEDULE,
        IntentType.EDIT_SCHEDULE_ITEM,
    }

    # Explicit user-controlled context is safe to reuse for both reads and writes.
    if not intent.person and explicit.get("person"):
        updates["person"] = explicit["person"]
    elif not intent.person and intent.intent in query_intents and state.get("last_person"):
        # Implicit history is read-only context only. Never let "what about sample child B?"
        # silently become the owner of a later mutation.
        updates["person"] = state["last_person"]

    if not intent.category and explicit.get("category") and intent.intent in query_intents | mutation_intents:
        updates["category"] = explicit["category"]
    elif not intent.category and state.get("last_category") and intent.intent in {IntentType.QUERY_NEXT_ACTIVITY, IntentType.QUERY_HISTORY}:
        updates["category"] = state["last_category"]

    if not intent.date_expression and explicit.get("date_context") and intent.intent in query_intents | mutation_intents:
        updates["date_expression"] = explicit["date_context"]
    elif not intent.date_expression and state.get("last_date_context") and intent.intent in {IntentType.QUERY_AGENDA, IntentType.QUERY_HISTORY}:
        updates["date_expression"] = state["last_date_context"]

    return intent.model_copy(update=updates) if updates else intent


def _clarification(payload: ProposalPayload) -> str:
    notes = " ".join(payload.validation_notes).casefold()
    if "член семьи" in notes or "неизвестный человек" in notes:
        if payload.intent.intent == IntentType.CLEAR_SCHEDULE:
            return "У кого нужно очистить расписание?"
        if payload.intent.intent == IntentType.EDIT_SCHEDULE_ITEM:
            return "У кого нужно изменить занятие?"
        if payload.intent.intent in {IntentType.CANCEL_EVENT, IntentType.RESCHEDULE_EVENT}:
            return "Для кого это изменение?"
        return "Для кого это нужно добавить? Например: «имя человека» или «другое имя»."
    if "дни недели" in notes:
        return "В какие дни это повторяется? Например: «среда, пятница и суббота» или «каждый день»."
    if "дат" in notes:
        return "На какую дату это относится?"
    if "время" in notes:
        return "Уточните время, пожалуйста, в формате вроде «17:00»."
    return "Нужно уточнение. Напишите недостающую деталь одним сообщением."


async def _natural_or_fallback(question: str, facts: str) -> str:
    try:
        return await naturalize_facts(question, facts)
    except Exception:
        log.exception("Natural answer generation failed")
        return facts


async def _conflict_notice(items: list, *, replacement_batch=None, heading: str = 'Возможные накладки') -> str:
    """Advisory warnings must never make a valid preview inaccessible."""
    try:
        warnings = await conflict_warnings(
            items, datetime.now(ZoneInfo(settings.family_timezone)).date(),
            agenda_for_date, replacement_batch=replacement_batch,
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception('CONFLICT_PREVIEW_UNAVAILABLE')
        return '\n\n⚠️ Проверка накладок временно недоступна. Проверьте расписание вручную.'
    return ('\n\n⚠️ ' + heading + ':\n' + '\n'.join('• ' + x for x in warnings)) if warnings else ''


async def _process_mutation(message: Message, inbox_id: int, source_text: str, intent: ExtractedIntent) -> None:
    assert message.from_user is not None
    gate = gate_intent(intent, ActionOrigin.USER_TEXT)
    if gate.decision == GateDecision.DENY:
        await message.answer("Не могу безопасно применить этот запрос. Ничего не изменено.")
        return
    if is_duty_text(source_text) and intent.intent in {
        IntentType.CREATE_EVENT, IntentType.CREATE_RECURRING,
        IntentType.CANCEL_EVENT, IntentType.RESCHEDULE_EVENT,
        IntentType.EDIT_SCHEDULE_ITEM,
    }:
        intent = intent.model_copy(update={'category': 'Дежурство'})
    payload = await build_proposal(intent, source_text=source_text)
    if payload.validation_status in {"REJECT", "CONFLICT"}:
        await message.answer(format_proposal(payload) + "\n\nНичего не изменено.")
        return
    if payload.validation_status == "AMBIGUOUS":
        await set_conversation_draft(message.chat.id, message.from_user.id, {
            "kind": "intent", "intent": intent.model_dump(mode="json"),
            # Keep the original untrusted wording for grounding after clarification.
            "original_source_text": source_text[:6000],
        })
        await message.answer(format_proposal(payload) + "\n\n❓ " + _clarification(payload))
        return
    notes = await _conflict_notice([payload], heading='Возможная накладка (записи не меняются)')
    proposal_id = await create_proposal(message.from_user.id, inbox_id, source_text, payload.model_dump(mode="json"))
    try:
        scope_notice = ('\n\n⏳ Выберите срок действия события, затем подтвердите запись.'
                        if scope_is_creation(payload.model_dump(mode='json')) else '')
        await message.answer(format_proposal(payload) + notes + scope_notice,
                             reply_markup=confirm_keyboard(proposal_id, payload))
    except BaseException:
        # The Telegram request may have been accepted despite a timeout. In that
        # case the rendered button is intentionally invalidated, never orphaned.
        await cancel_proposal_atomic(proposal_id, message.from_user.id)
        raise
    await clear_conversation_draft(message.chat.id, message.from_user.id)


async def _complete_group_schedule(message: Message, inbox_id: int, source: str,
                                   person: str, group: str,
                                   source_type: BatchSourceType = BatchSourceType.TEXT,
                                   *, requester_user_id: int | None = None) -> bool:
    """Import one confirmed group, with context understood before this call.

    AI may route an ambiguous intent; it never re-examines the validated slots
    as a mandatory gate. Calendar writes require explicit proposal confirmation.
    """
    uid = requester_user_id if requester_user_id is not None else message.from_user.id
    if len(source) > MAX_GROUP_SOURCE_CHARS:
        await message.answer('Расписание слишком большое для безопасного импорта. Разделите документ на части. Ничего не записано.')
        return True
    report = analyze_group_schedule(source, group)
    bound_issues = group_calendar_bound_issues(source, group)
    if bound_issues:
        await message.answer('Найдены даты или сезонные ограничения для выбранной группы. ' + bound_issues[0] + '\nНичего не записано.')
        return True
    if report.unresolved:
        detail = '\n'.join('• ' + x for x in report.unresolved[:5])
        await message.answer('Не удалось безопасно разобрать все интервалы:\n' + detail + '\nНичего не записано. Уточните строки или пришлите более чёткий источник.')
        return True
    slots = report.slots
    if not slots:
        await message.answer("Не нашёл подтверждённых занятий этой группы. Ничего не записано.")
        return True
    if len(slots) > settings.batch_max_items:
        await message.answer("Расписание превышает лимит импорта. Ничего не записано.")
        return True
    # For clear text, do not call the AI a second time to reproduce facts that
    # the source parser has already established. No dependence on consent,
    # provider uptime, or a model's arbitrary kind/weekday normalization.
    extraction = grounded_records_from_slots(slots, person, group)
    batch = await build_batch_proposal(extraction, source_type,
                                      forced_person=person, import_mode='add')
    if batch.validation_status not in {'SAFE', 'NEEDS_CONFIRMATION'}:
        await send_batch_preview(message, batch, note='\n\nНужна правка или уточнение; ничего не записано.')
        return True
    selected_pid = await db_person_id(person)
    if selected_pid is not None:
        batch = batch.model_copy(update={'bmx_group_selection': {
            'person_id': str(selected_pid), 'person': person, 'group': group,
        }})
    try:
        proposal_id = await create_proposal(
            uid, inbox_id, source, batch.model_dump(mode='json'))
        await send_batch_preview(message, batch, proposal_id=proposal_id,
                                 note='\n\nРежим: ДОБАВЛЕНИЕ, существующее расписание не заменяется. '
                                      'Проверьте выбранную группу; сохранение только после подтверждения.')
    except Exception:
        log.warning('GROUP_SCHEDULE_PREVIEW_FAILED', exc_info=False)
        await message.answer('Не удалось подготовить предпросмотр. Ничего не записано.')
        return True
    await clear_conversation_draft(message.chat.id, uid)
    return True


async def _handle_group_schedule(message: Message, inbox_id: int, source: str,
                                 instruction: str, *, source_type: BatchSourceType = BatchSourceType.TEXT,
                                 requester_user_id: int | None = None) -> bool:
    """Recognize a source and wait for the explicit user-group mapping if absent."""
    if looks_like_replace_multigroup(source, hint=instruction):
        await message.answer(
            'Вы попросили заменить групповое расписание. Автоматическая замена '
            'пока не поддерживается. Ничего не записано. Пришлите расписание '
            'с запросом на добавление или выполните отдельную ручную замену.'
        )
        return True
    if not looks_like_multigroup(source, hint=instruction):
        if looks_like_unclassified_multigroup(source, hint=instruction):
            await message.answer('Обнаружено расписание нескольких групп, но вид спорта не подтверждён. Уточните вид занятий (например, BMX) и отправьте расписание снова. Ничего не записано.')
            return True
        return False
    uid = requester_user_id if requester_user_id is not None else message.from_user.id
    people = await get_people()
    person, group = requested_owner(instruction, people)
    if person and group:
        return await _complete_group_schedule(message, inbox_id, source, person, group, source_type, requester_user_id=uid)
    if len(source) > MAX_GROUP_SOURCE_CHARS:
        await message.answer('Расписание слишком большое для безопасного импорта. Ничего не записано.')
        return True
    await set_conversation_draft(message.chat.id, uid, {
        'kind': 'group_schedule', 'source_text': source,
        'source_type': source_type.value,
        'source_inbox_id': inbox_id,
    })
    await message.answer(
        'В расписании несколько возрастных групп. Уточните, кого и какую группу ' 
        'выбрать, например: «Тимур в средней группе». Ничего не записано.'
    )
    return True


def draft_switch_keyboard(token: str) -> InlineKeyboardMarkup:
    """A switch decision applies only to the exact pending workflow."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='▶️ Продолжить черновик', callback_data=f'draft:resume:{token}')],
        [InlineKeyboardButton(text='🗑 Отменить и перейти', callback_data=f'draft:discard_and_switch:{token}')],
    ])


async def protect_draft_for_switch(message: Message, target: str) -> bool:
    """Prevent a new wizard from silently destroying a meaningful old draft."""
    if not message.from_user:
        return False
    uid = message.from_user.id
    draft = await get_conversation_draft(message.chat.id, uid)
    if not draft:
        return False
    if draft.get('kind') == '_expired_draft':
        await clear_conversation_draft(message.chat.id, uid)
        return False
    if draft.get('kind') not in {'intent','group_schedule','batch','period_wizard','manual_edit_input','period_photo_wait','holiday_photo_wait'}:
        return False
    if draft.get('pending_switch_target') != target:
        draft['pending_switch_target'] = target
        draft['_action_token'] = secrets.token_hex(8)
        await set_conversation_draft(message.chat.id, uid, draft)
    token = await _draft_action_token(message.chat.id, uid, draft)
    await message.answer('Есть незавершённый черновик. Продолжить его или отменить и перейти?',
                         reply_markup=draft_switch_keyboard(token))
    return True


async def protect_callback_draft_for_switch(callback: CallbackQuery, target: str) -> bool:
    """Guard inline-entry paths, including keyboards from older Telegram messages.

    CallbackQuery.message.from_user is the bot; only callback.from_user is the
    actual actor. Never delegate this authorization to the message object.
    """
    if not callback.message:
        return False
    chat_id, uid = callback.message.chat.id, callback.from_user.id
    draft = await get_conversation_draft(chat_id, uid)
    if not draft:
        return False
    if draft.get('kind') == '_expired_draft':
        await clear_conversation_draft(chat_id, uid)
        return False
    if draft.get('kind') not in {'intent', 'group_schedule', 'batch', 'period_wizard', 'manual_edit_input', 'period_photo_wait', 'holiday_photo_wait'}:
        return False
    if draft.get('pending_switch_target') != target:
        draft['pending_switch_target'] = target
        draft['_action_token'] = secrets.token_hex(8)
        await set_conversation_draft(chat_id, uid, draft)
    token = await _draft_action_token(chat_id, uid, draft)
    await callback.message.answer(
        'Есть незавершённый черновик. Продолжить его или отменить и перейти?',
        reply_markup=draft_switch_keyboard(token),
    )
    await callback.answer('Выберите действие для черновика')
    return True


def draft_suspended_keyboard(token: str) -> InlineKeyboardMarkup:
    """Read-only detours can resume or cancel, but do not open another wizard."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='▶️ Продолжить черновик', callback_data=f'draft:resume:{token}')],
        [InlineKeyboardButton(text='❌ Отменить черновик', callback_data=f'draft:cancel:{token}')],
    ])


async def _draft_action_token(chat_id: int, uid: int, draft: dict) -> str:
    """Bind a potentially destructive inline button to this one draft.

    Existing drafts receive their token lazily. New workflows generate a fresh
    token rather than reusing a token from an older Telegram keyboard.
    """
    token = draft.get('_action_token')
    if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{16}', token):
        token = secrets.token_hex(8)
        draft['_action_token'] = token
        await set_conversation_draft(chat_id, uid, draft)
    return token


async def _try_continue_draft(message: Message, text: str, inbox_id: int) -> bool:
    assert message.from_user is not None
    draft = await get_conversation_draft(message.chat.id, message.from_user.id)
    if not draft:
        return False
    if draft.get('kind') == 'scope_start_date':
        if text.strip().casefold() in {'отмена', 'стоп', 'cancel'}:
            await clear_conversation_draft_if_current(message.chat.id, message.from_user.id, draft)
            await message.answer('Выбор недели отменён. Изменений нет.')
            return True
        try:
            proposal = await get_proposal(int(draft['proposal_id']))
            if (not proposal or proposal['status'] != 'pending'
                    or int(proposal['requester_user_id']) != message.from_user.id
                    or proposal['payload'].get('server_scope')
                    or scope_fingerprint(proposal['payload']) != draft['fingerprint']):
                raise ValueError('Черновик изменился или устарел')
            chosen = date.fromisoformat(scope_end(text))
            start_day = scope_monday(chosen)
            mode = draft['mode']
            if mode == 'WEEK':
                await clear_conversation_draft_if_current(message.chat.id, message.from_user.id, draft)
                end_day = start_day + timedelta(days=6)
                await message.answer(
                    f'Неделя {start_day:%d.%m.%Y}–{end_day:%d.%m.%Y}.\n'
                    'Выберите добавление или замену ТОЛЬКО этой недели.',
                    reply_markup=_scope_week_action_keyboard(int(draft['proposal_id']), start_day))
            elif mode == 'UNTIL_DATE':
                await set_conversation_draft(message.chat.id, message.from_user.id, {
                    'kind': 'scope_end_date', 'proposal_id': int(draft['proposal_id']),
                    'start': start_day.isoformat(), 'fingerprint': draft['fingerprint'],
                })
                await message.answer(
                    f'Регулярно начиная с {start_day:%d.%m.%Y}. '
                    'Введите дату окончания ДД.ММ.ГГГГ включительно.')
            elif mode == 'FOREVER':
                selected, shape, summary = await _seal_scope(
                    int(draft['proposal_id']), message.from_user.id, 'FOREVER',
                    start=start_day.isoformat(), expected_sha256=draft['fingerprint'])
                await clear_conversation_draft_if_current(message.chat.id, message.from_user.id, draft)
                await _scope_final_preview(message, int(draft['proposal_id']), selected, shape, summary)
            else:
                raise ValueError('Некорректный режим')
        except (ValueError, TypeError, KeyError, PermissionError) as exc:
            await message.answer('Неделя не выбрана: ' + str(exc)[:240] +
                                 '\nВведите ДД.ММ.ГГГГ либо «отмена».')
        return True
    if draft.get('kind') == 'scope_end_date':
        if text.strip().casefold() in {'отмена', 'стоп', 'cancel'}:
            await clear_conversation_draft_if_current(message.chat.id, message.from_user.id, draft)
            await message.answer('Выбор срока отменён. Никаких событий не добавлено.')
            return True
        try:
            final_end = scope_end(text)
            selected, shape, summary = await _seal_scope(
                int(draft['proposal_id']), message.from_user.id, 'UNTIL_DATE',
                start=str(draft['start']), end=final_end,
                expected_sha256=str(draft['fingerprint']),
            )
            await clear_conversation_draft_if_current(message.chat.id, message.from_user.id, draft)
            await _scope_final_preview(message, int(draft['proposal_id']), selected, shape, summary)
        except (ValueError, TypeError, KeyError, PermissionError) as exc:
            await message.answer('Дата или период не подходят: ' + str(exc)[:240] +
                                 '\nВведите ДД.ММ.ГГГГ или «отмена». Пока ничего не записано.')
        return True
    if draft.get('kind') == '_expired_draft':
        await clear_conversation_draft(message.chat.id, message.from_user.id)
        await message.answer('⏳ Предыдущий черновик истёк и сброшен. Обрабатываю новое сообщение.')
        return False
    # Cancellation must win over BOTH switch and read-only suspension states.
    # A stale read must not delete a subsequently replaced draft.
    if text.strip().casefold() in {'отмена', 'отмени', 'cancel', 'стоп'}:
        cleared = await clear_conversation_draft_if_current(message.chat.id, message.from_user.id, draft)
        if not cleared:
            await message.answer('Черновик уже изменился. Повторите отмену для текущего черновика.')
            return True
        if draft.get('kind') == 'manual_edit_input':
            sid = int(draft.get('session_id') or 0)
            if sid:
                await set_manual_edit_status(sid, chat_id=message.chat.id,
                                             user_id=message.from_user.id, status='cancelled')
        await message.answer('Черновик отменён. Существующее расписание не изменено.')
        return True
    if draft.get('pending_switch_target'):
        token = await _draft_action_token(message.chat.id, message.from_user.id, draft)
        await message.answer('Выберите действие для незавершённого черновика.', reply_markup=draft_switch_keyboard(token))
        return True
    if draft.get('suspended_by_view'):
        token = await _draft_action_token(message.chat.id, message.from_user.id, draft)
        await message.answer('Черновик приостановлен после просмотра. Продолжите или отмените его.',
                             reply_markup=draft_suspended_keyboard(token))
        return True
    if draft.get('kind') == 'group_schedule':
        people = await get_people()
        person, group = requested_owner(text, people)
        if looks_like_multigroup(text):
            await clear_conversation_draft(message.chat.id, message.from_user.id)
            return False
        if not person or not group:
            if not _person_mentions(text, people) and not re.search(
                r'(?i)\b(?:группа|группу|группе|группы|группой|группах|он|она|сын|дочь|младшая|средняя|старшая)\b', text):
                # Keep the source: a mistaken response is not consent to discard.
                await message.answer('Черновик расписания сохранён. Уточните: «Тимур в средней группе» '
                                     'или напишите «отмена».')
                return True
            await message.answer('Укажите человека и группу: «Тимур в средней группе». Ничего не записано.')
            return True
        source = str(draft.get('source_text') or '')
        source_type = BatchSourceType(draft.get('source_type', 'text'))
        original_inbox_id = int(draft.get('source_inbox_id') or inbox_id)
        return await _complete_group_schedule(message, original_inbox_id, source, person, group, source_type)
    if draft.get("kind") == "batch" and looks_like_multigroup(text):
        await clear_conversation_draft(message.chat.id, message.from_user.id)
        return False

    if draft.get("kind") == "batch":
        # A fully re-stated schedule is a new request, not an answer about the
        # owner of an old ambiguous batch. Explicit new data must take priority.
        if reconstruct_weekly_schedule(text, await get_people()) is not None:
            await clear_conversation_draft(message.chat.id, message.from_user.id)
            return False

    if draft.get("kind") == "intent":
        # A fresh recognizable command must not be swallowed by an old LLM draft.
        people = await get_people()
        state = await get_conversation_state(message.chat.id, message.from_user.id) or {}
        fresh = (
            fast_clear_intent(text, people)
            or fast_edit_intent(text, people, state)
            or fast_period_intent(text, people, state)
            or fast_query_intent(text, people, state)
            or fast_mutation_intent(text, people, state)
            or fast_single_event_intent(text, people, state)
        )
        if fresh is not None:
            await clear_conversation_draft(message.chat.id, message.from_user.id)
            return False

    if draft.get("kind") == "period_wizard":
        period_kind = str(draft.get("period_kind") or "")
        persons = [str(x) for x in (draft.get("persons") or []) if x]
        stage = str(draft.get("stage") or "start")
        if period_kind not in {"vacation", "school_holiday"} or not persons:
            await clear_conversation_draft(message.chat.id, message.from_user.id)
            await message.answer("Сессия периода повреждена. Откройте «Добавить» заново.")
            return True

        if stage == "start":
            full = parse_period_range(text)
            if full:
                await _create_period_proposal_from_dates(
                    message, inbox_id=inbox_id, source_text=text,
                    period_kind=period_kind, persons=persons,
                    start_iso=full[0], end_iso=full[1],
                )
                return True
            start_iso = resolve_date_expression(text)
            if not start_iso:
                await message.answer(
                    "Не понял дату начала. Например: «12 октября» или сразу «с 12 по 25 октября»."
                )
                return True
            await set_conversation_draft(
                message.chat.id, message.from_user.id,
                {
                    "kind":"period_wizard","period_kind":period_kind,
                    "persons":persons,"stage":"end","start_iso":start_iso,
                    "_action_token": draft.get('_action_token') or secrets.token_hex(8),
                },
            )
            token = (await get_conversation_draft(message.chat.id, message.from_user.id))['_action_token']
            await message.answer(
                f"Начало: {ru_date(start_iso)}. Теперь введите дату окончания.\n"
                "Можно написать дату или длительность, например «14 дней» / «2 недели».",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text='❌ Отмена', callback_data=f'period:cancel:{token}')
                ]]),
            )
            return True

        if stage == "end":
            start_iso = str(draft.get("start_iso") or "")
            if not start_iso:
                await clear_conversation_draft(message.chat.id, message.from_user.id)
                return False
            clean = text.casefold().strip()
            duration_days = None
            m = re.fullmatch(r"(\d{1,3})\s*дн(?:я|ей|ь)?", clean)
            if m:
                duration_days = int(m.group(1))
            else:
                m = re.fullmatch(r"(\d{1,2})\s*недел(?:я|и|ь)?", clean)
                if m:
                    duration_days = int(m.group(1)) * 7
            if duration_days:
                end_iso = (date.fromisoformat(start_iso) + timedelta(days=duration_days - 1)).isoformat()
            else:
                end_iso = resolve_date_expression(text)
            if not end_iso:
                await message.answer("Не понял дату окончания. Например: «25 октября», «14 дней» или «2 недели».")
                return True
            if end_iso < start_iso:
                await message.answer("Дата окончания раньше начала. Введите окончание ещё раз.")
                return True
            await _create_period_proposal_from_dates(
                message, inbox_id=inbox_id, source_text=text,
                period_kind=period_kind, persons=persons,
                start_iso=start_iso, end_iso=end_iso,
            )
            return True

    if draft.get("kind") == "manual_edit_input":
        sid = int(draft.get("session_id") or 0)
        field = str(draft.get("field") or "")
        session = await get_manual_edit_session(sid, chat_id=message.chat.id, user_id=message.from_user.id)
        if not session:
            await clear_conversation_draft(message.chat.id, message.from_user.id)
            await message.answer("Сессия ручной правки истекла. Откройте «Правка» заново.")
            return True

        raw = text.strip()
        changes: dict[str, object] = {}
        preview = ""
        if field == "title":
            if not raw or len(raw) > 120:
                await message.answer("Введите короткое название до 120 символов.")
                return True
            changes = {"title": raw}
            preview = f"Новое название: {raw}"
        elif field == "location":
            value = None if raw.casefold() in {"-", "нет", "без места", "очистить"} else raw[:160]
            changes = {"location": value}
            preview = f"Новое место: {value or 'не указано'}"
        elif field == "period":
            full = parse_period_range(raw)
            if not full:
                await message.answer(
                    "Введите диапазон, например «с 12 по 25 октября» или «12.10.2026 - 25.10.2026»."
                )
                return True
            changes = {"event_date": full[0], "end_date": full[1]}
            preview = f"Новый период: {ru_date(full[0])} — {ru_date(full[1])}"
        elif field == "time":
            if raw.casefold() in {"-", "нет", "без времени", "очистить"}:
                changes = {"start_time": None, "end_time": None}
                preview = "Время будет очищено."
            else:
                m = re.fullmatch(r"\s*(\d{1,2})[:.](\d{2})(?:\s*[-–—]\s*(\d{1,2})[:.](\d{2}))?\s*", raw)
                if not m:
                    await message.answer("Формат времени: 17:00 или 17:00-18:30.")
                    return True
                sh, sm = int(m.group(1)), int(m.group(2))
                eh = int(m.group(3)) if m.group(3) is not None else None
                em = int(m.group(4)) if m.group(4) is not None else None
                if sh > 23 or sm > 59 or (eh is not None and (eh > 23 or em is None or em > 59)):
                    await message.answer("Некорректное время.")
                    return True
                start_value = f"{sh:02d}:{sm:02d}"
                end_value = f"{eh:02d}:{em:02d}" if eh is not None else None
                validation_error = validate_time_choice(start_value, end_value)
                if validation_error:
                    await message.answer(validation_error)
                    return True
                changes = {"start_time": start_value, "end_time": end_value}
                preview = f"Новое время: {start_value}" + (f"–{end_value}" if end_value else "")
        else:
            await clear_conversation_draft(message.chat.id, message.from_user.id)
            return False

        ok = await set_manual_edit_pending(
            sid, chat_id=message.chat.id, user_id=message.from_user.id,
            field_name=field, changes=changes,
        )
        await clear_conversation_draft(message.chat.id, message.from_user.id)
        if not ok:
            await message.answer("Не удалось сохранить правку: сессия устарела.")
            return True
        await message.answer(
            f"✏️ Ручная правка\n\n{preview}\n\nПрименить?",
            reply_markup=manual_edit_confirm_keyboard(sid),
        )
        return True

    if draft.get("kind") == "intent":
        state = await get_conversation_state(message.chat.id, message.from_user.id)
        people = await get_people()
        draft_intent = ExtractedIntent.model_validate(draft["intent"])
        source_with_clarification = (str(draft.get('original_source_text') or '').strip()
                                     + '\n' + text).strip()
        named_reply = find_person_in_text(text, people)
        if not draft_intent.person and named_reply and len(text.split()) <= 4:
            intent = draft_intent.model_copy(update={"person": named_reply, "ambiguity_reason": None})
            await _process_mutation(message, inbox_id, source_with_clarification, intent)
            return True
        try:
            intent = await refine_draft(draft["intent"], text, conversation_state=state, user_id=message.from_user.id)
        except Exception as exc:
            await message.answer(
                "ИИ сейчас временно недоступен. Черновик сохранён. "
                "Можно повторить позже или использовать «Правка» для ручного изменения расписания."
            )
            return True
        # Preserve already grounded slots. A refinement response may fill blanks,
        # but cannot silently replace the action, owner, date or target.
        updates = {"intent": draft_intent.intent, "ambiguity_reason": None}
        for slot in ("person", "date_expression", "original_reference", "category", "title"):
            old = getattr(draft_intent, slot)
            if old:
                updates[slot] = old
        intent = intent.model_copy(update=updates)
        await _process_mutation(message, inbox_id, source_with_clarification, intent)
        return True

    if draft.get("kind") == "batch":
        people = await get_people()
        batch = BatchProposalPayload.model_validate(draft["payload"])
        missing_owner = [item for item in batch.items if not item.intent.person]
        # A two-person reply is *not* an instruction to assign everyone to the
        # first matching name. Existing owners must never be overwritten.
        named = [p for p in people if re.search(r"(?<!\w)" + re.escape(p) + r"(?!\w)", text, re.I)]
        if missing_owner and len(named) != 1:
            await message.answer(
                "Не могу однозначно назначить получателя. "
                "Напишите одно имя для незаполненных записей либо отправьте "
                "расписание с именами перед соответствующими строками. "
                "Уже определённые владельцы останутся без изменений."
            )
            return True
        if not missing_owner:
            details = _batch_ambiguity_details(batch)
            await message.answer(
                "Участники записей уже распознаны. "
                "Повторять имена не требуется.\n\n"
                + details
                + "\n\nЧерновик сохранён. Для нового разбора отправьте уточнённое расписание "
                  "целиком либо напишите «отмена»."
            )
            return True
        person = named[0]
        new_items = []
        for item in batch.items:
            if not item.intent.person:
                item = item.model_copy(update={"intent": item.intent.model_copy(update={"person": person})})
            new_items.append(await build_proposal(item.intent))
        statuses = {x.validation_status for x in new_items}
        overall = "NEEDS_CONFIRMATION" if statuses <= {"SAFE", "NEEDS_CONFIRMATION"} else "AMBIGUOUS"
        batch = batch.model_copy(update={"items": new_items, "validation_status": overall})
        if overall != "NEEDS_CONFIRMATION":
            await set_conversation_draft(message.chat.id, message.from_user.id, {
                "kind": "batch", "payload": batch.model_dump(mode="json"),
                "source_session_id": draft.get("source_session_id"),
            })
            await message.answer(format_batch_proposal(batch) + "\n\n" + _batch_ambiguity_details(batch))
            return True
        proposal_id = await create_proposal(message.from_user.id, inbox_id, text, batch.model_dump(mode="json"))
        source_session_id = draft.get('source_session_id')
        if source_session_id:
            await update_wizard_session(int(source_session_id), chat_id=message.chat.id,
                                        user_id=message.from_user.id, status='await_confirm',
                                        proposal_id=proposal_id,
                                        payload_json=json.dumps(batch.model_dump(mode='json'), ensure_ascii=False))
        await clear_conversation_draft(message.chat.id, message.from_user.id)
        await send_batch_preview(message, batch, proposal_id=proposal_id)
        return True
    return False


def _batch_ambiguity_details(batch: BatchProposalPayload) -> str:
    """Explain the *actual* unresolved fields instead of asking for an owner again."""
    reasons = []
    for index, item in enumerate(batch.items, 1):
        if item.validation_status in {"SAFE", "NEEDS_CONFIRMATION"}:
            continue
        why = "; ".join(item.validation_notes) or item.intent.ambiguity_reason or "Данные записи неоднозначны"
        reasons.append(f"{index}. {item.intent.person or 'Получатель ?'}: {why}")
    if batch.validation_notes:
        reasons.extend(batch.validation_notes[:3])
    if not reasons:
        return "Необходимо уточнить данные расписания, а не повторять имена."
    return "Требуют уточнения:\n" + "\n".join(reasons[:8])


async def send_batch_preview(message: Message, batch: BatchProposalPayload,
                             *, proposal_id: int | None = None, note: str = '',
                             choice_keyboard: InlineKeyboardMarkup | None = None,
                             scope_confirmed: bool = False) -> None:
    """Show all entries, never truncate silently before a bulk commit."""
    # A pre-mode preview must not report clashes with entries that may be
    # intentionally replaced. After mode selection the scope is known.
    extra = (await _conflict_notice(batch.items, replacement_batch=batch)
             if choice_keyboard is None else '')
    scope_notice = ('\n\n⏳ СРОК ДЕЙСТВИЯ НЕ ВЫБРАН. Ничего не будет сохранено, '
                    'пока вы не выберете период и не подтвердите итоговый список.'
                    if proposal_id is not None and not scope_confirmed and
                       scope_is_creation(batch.model_dump(mode='json')) else '')
    full = format_batch_proposal(batch, max_lines=len(batch.items)) + extra + note + scope_notice
    lines = full.split('\n')
    parts: list[str] = []
    buffer = ''
    for line in lines:
        if len(line) > 3400:
            line = line[:3400] + '… [слишком длинная строка, проверьте источник]'
        if len(buffer) + len(line) + 1 > 3500 and buffer:
            parts.append(buffer.rstrip())
            buffer = ''
        buffer += line + '\n'
    if buffer.strip():
        parts.append(buffer.rstrip())
    try:
        for index, part in enumerate(parts):
            keyboard = (confirm_keyboard(proposal_id, batch, scope_confirmed=scope_confirmed) if proposal_id is not None else choice_keyboard) if index == len(parts)-1 else None
            await message.answer(part, reply_markup=keyboard)
    except BaseException:
        if proposal_id is not None:
            # A callback.message is authored by the bot, not the request owner.
            # Read the stored requester rather than trusting message.from_user.
            existing = await get_proposal(proposal_id)
            if existing:
                await cancel_proposal_atomic(proposal_id, int(existing['requester_user_id']))
        raise


async def _process_multi_message(message: Message, inbox_id: int, text: str,
                                 plan: MessagePlan, state: dict | None, people: list[str]) -> None:
    """All-or-nothing preview of conversational batch, no changes until callback."""
    uid = message.from_user.id
    # Destructive mixed actions need dedicated target selection. Never execute in a batch.
    if is_duty_text(text):
        await message.answer('Несколько действий с дежурствами в одном сообщении пока не поддерживаются. '
                             'Отправьте их отдельными сообщениями. Ничего не изменено.')
        return
    if any(a.intent not in {IntentType.CREATE_EVENT, IntentType.CREATE_RECURRING} for a in plan.actions):
        await message.answer('В сообщении несколько разных действий. Чтобы не ошибиться, разделите чтение/удаление и добавление.')
        return
    explicit = _explicit_context(state)
    mentioned = {name for name in people if find_person_in_text(text, [name]) == name}
    myself = bool(re.search(r'\b(у\s+меня|мой|моя|мои|мне)\b', text.casefold()))
    caller = await get_user(uid) if myself else None
    self_person = caller.get('person_name') if caller else None
    proposals = []
    for action in plan.actions:
        # An LLM must not silently invent or inherit a person's identity.
        person = action.person
        if person and person not in people:
            person = None
        if not person or (not explicit.get('person') and person not in mentioned and not myself):
            person = explicit.get('person') or self_person
        if not person and len(people) == 1:
            person = None  # still require explicit intent for mutating operations
        action = action.model_copy(update={'person': person})
        action = await _merge_context(action, state)
        if gate_intent(action, ActionOrigin.USER_TEXT).decision == GateDecision.DENY:
            await message.answer('Часть запроса не разрешена. Ничего не изменено.')
            return
        proposals.append(await build_proposal(action))
    states = {p.validation_status for p in proposals}
    overall = ('REJECT' if 'REJECT' in states else
               'AMBIGUOUS' if states & {'AMBIGUOUS','CONFLICT'} else 'NEEDS_CONFIRMATION')
    batch = BatchProposalPayload(source_type=BatchSourceType.TEXT, source_summary='События из сообщения',
                                 items=proposals, validation_status=overall, import_mode='add')
    if overall != 'NEEDS_CONFIRMATION':
        await set_conversation_draft(message.chat.id, uid,
                                     {'kind': 'batch', 'payload': batch.model_dump(mode='json')})
        await send_batch_preview(message, batch, note='\n\n❓ Уточните недостающего человека или дату. Пока ничего не сохранено.')
        return
    await clear_conversation_draft(message.chat.id, uid)
    proposal_id = await create_proposal(uid, inbox_id, text, batch.model_dump(mode='json'))
    await send_batch_preview(message, batch, proposal_id=proposal_id)


async def _handle_duty_batch(message: Message, inbox_id: int, text: str) -> None:
    """Ground each shift in the submitted text; never accept AI-supplied dates."""
    uid = message.from_user.id
    if settings.ai_edit_v0811_enabled:
        await message.answer('Массовое добавление недоступно в экспериментальном режиме двух подтверждений. '
                             'Ничего не сохранено.')
        return
    try:
        batch_input = parse_duty_batch(
            text, await get_people(),
            today=datetime.now(ZoneInfo(settings.family_timezone)).date(),
            limit=min(40, settings.batch_max_items),
        )
    except DutyBatchError as exc:
        await message.answer('Дежурства не добавлены. ' + str(exc)[:350])
        return
    payloads = []
    try:
        for shift in batch_input.entries:
            intent = ExtractedIntent(
                intent=IntentType.CREATE_EVENT, person=batch_input.person,
                title='Дежурство', category='Дежурство',
                date_expression=shift.day.isoformat(),
                start_time=shift.start_time, end_time=shift.end_time,
            )
            per_date_source = ('Дежурство ' + f'{shift.start_time}–{shift.end_time}'
                               if shift.start_time else 'Дежурство')
            payloads.append(await build_proposal(intent, source_text=per_date_source))
        bad = [p for p in payloads if p.validation_status not in {'SAFE','NEEDS_CONFIRMATION'}]
        if bad:
            await send_batch_preview(message, BatchProposalPayload(
                source_type=BatchSourceType.TEXT, source_summary='Дежурства', items=payloads,
                validation_status='REJECT', import_mode='add'),
                note='\n\nНайдены ошибочные записи. Ничего не сохранено.')
            return
        # Refuse a second duty on a day already containing a duty.
        # Confirmation repeats this check transactionally to prevent races.
        for shift in batch_input.entries:
            saved_on_day = await agenda_for_date(shift.day, batch_input.person)
            if any(category_key_for_value(x.category_key or x.category) == 'duty'
                   for x in saved_on_day):
                await message.answer('Дежурство на ' + shift.day.strftime('%d.%m.%Y') +
                                     ' уже записано. Ничего не изменено; откройте «Правка».')
                return
        # Advisory overlap detection has no authority to bypass the commit gate.
        # Refuse known clashes and fail closed if calendar inspection fails.
        warnings = await conflict_warnings(
            payloads, datetime.now(ZoneInfo(settings.family_timezone)).date(), agenda_for_date)
        if warnings:
            await message.answer('Есть пересечения с уже существующим расписанием:\n' +
                                 '\n'.join('• '+s for s in warnings[:6]) +
                                 '\n\nПакет не сохранён. Уточните даты или время.')
            return
        batch = BatchProposalPayload(
            source_type=BatchSourceType.TEXT,
            source_summary=f'Дежурства · {batch_input.person}',
            items=payloads, validation_status='NEEDS_CONFIRMATION', import_mode='add',
        )
        proposal_id = await create_proposal(uid, inbox_id, text, batch.model_dump(mode='json'))
        notice = ('\n\nГод для дат без года определён автоматически; проверьте его в списке.'
                  if batch_input.year_inferred else '')
        await send_batch_preview(
            message, batch, proposal_id=proposal_id,
            note='\n\nРежим: ДОБАВИТЬ ВСЕ (без замены существующих). '
                 'До подтверждения ни одна запись не создаётся.' + notice,
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception('DUTY_BATCH_PREVIEW_FAILED')
        await message.answer('Не удалось безопасно подготовить пакет дежурств. Ничего не сохранено.')


async def _handle_intent(message: Message, text: str) -> None:
    assert message.from_user is not None
    uid = message.from_user.id
    digest = hashlib.sha256((text or "").encode("utf-8")).hexdigest()
    inbox_id, is_new = await insert_inbox(message.chat.id, message.message_id, uid, digest, text, None)
    if not is_new:
        return
    # Multi-date duty entries use deterministic parsing, never the multi-action LLM.
    if looks_like_duty_batch(text):
        await _handle_duty_batch(message, inbox_id, text)
        return
    # Source text is authoritative even when AI/multi-action parser discards an
    # owner or the second time. This also prevents stale draft reassignment.
    if is_duty_text(text):
        issue = text_safety_issue(text, await get_people())
        if issue:
            await message.answer(issue)
            return
    if settings.ai_edit_v0811_enabled and ai_edit.likely_time_edit(text):
        try:
            session, nonce = await ai_edit.create_session(text, message.chat.id, uid)
            meaning = session['meaning']
            sid, rev = session['id'], session['revision']
            if session['stage'] == 'AWAIT_SCOPE':
                keyboard = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text='Только один день', callback_data=ai_edit.callback(sid,'so',rev,nonce))],
                    [InlineKeyboardButton(text='Вся серия', callback_data=ai_edit.callback(sid,'ss',rev,nonce))],
                    [InlineKeyboardButton(text='Отмена', callback_data=ai_edit.callback(sid,'xs',rev,nonce))],
                ])
                await message.answer(
                    f'Найдено: {meaning["person"]}, {meaning["title"]} '
                    f'{meaning["old_start"]}–{meaning["old_end"]} → '
                    f'{meaning["new_start"]}–{meaning["new_end"]}.\n'
                    'Изменить только ближайшую указанную дату или будущую серию?', reply_markup=keyboard)
            else:
                await message.answer(ai_edit.meaning_text(meaning), reply_markup=ai_edit_meaning_keyboard(sid,rev,nonce))
        except asyncio.CancelledError:
            raise
        except ValueError as exc:
            await message.answer('Нужно уточнить изменение: ' + str(exc)[:350] + '\nНичего не записано.')
        except Exception:
            log.warning('AI_EDIT_PARSE_OR_VALIDATION_FAIL',exc_info=False)
            await message.answer('Не удалось безопасно разобрать изменение через DeepSeek. '
                                 'Ничего не изменено. Уточните человека, дату и занятие или повторите позже.')
        return
    if await _try_continue_draft(message, text, inbox_id):
        return
    if await _handle_group_schedule(message, inbox_id, text, text):
        return

    state = await get_conversation_state(message.chat.id, uid)
    try:
        from .family import labels
        people = await labels()
        plan = None
        try:
            recent = await recent_user_messages(message.chat.id, uid, message.message_id,
                                                minutes=settings.conversation_ttl_minutes)
            plan = await interpret_message(text, conversation_state=state, recent_messages=recent, user_id=uid)
        except Exception:
            log.warning('AI_PLAN_FALLBACK', exc_info=False)
        # Source-grounded safety: rebuild explicitly written weekly slots when
        # their owners, weekdays and distinct time intervals are unambiguous.
        # An LLM may collapse Mon 15:40 / Fri 18:00 into one wrong template.
        weekly = reconstruct_weekly_schedule(text, people)
        if weekly is not None:
            plan = weekly
        lost_intervals = missing_source_intervals(text, plan)
        if lost_intervals:
            displayed = ", ".join(f"{start}–{end}" for start, end in sorted(lost_intervals))
            await message.answer(
                "В тексте указаны интервалы, которых нет в распознанном расписании: "
                + displayed + ". Ничего не записано. "
                "Пришлите расписание отдельными строками с именем, днём и временем."
            )
            return
        # A deterministic duty query must not be rewritten as an unfiltered
        # agenda by the cloud model, even if it returns a syntactically valid plan.
        duty_read = fast_query_intent(text, people, state) if is_duty_text(text) else None
        if duty_read and duty_read.category == 'Дежурство':
            plan = MessagePlan(actions=[duty_read])
        if plan and len(plan.actions) > 1:
            if settings.ai_edit_v0811_enabled and any(a.intent in {
                IntentType.CREATE_EVENT, IntentType.CREATE_RECURRING, IntentType.CANCEL_EVENT,
                IntentType.RESCHEDULE_EVENT, IntentType.EDIT_SCHEDULE_ITEM, IntentType.CLEAR_SCHEDULE,
                IntentType.ADD_HOLIDAY} for a in plan.actions):
                await message.answer('Пакетные изменения через текст в экспериментальном AI-режиме заблокированы. '
                                     'Используйте кнопку «Добавить» или отключите эксперимент. Ничего не записано.')
                return
            await _process_multi_message(message, inbox_id, text, plan, state, people)
            return
        intent = (plan.actions[0] if plan and plan.actions and plan.actions[0].intent not in
                  {IntentType.UNKNOWN, IntentType.GENERAL_QUESTION} else None)
        if intent is None:
            intent = fast_clear_intent(text, people)
        if intent is None:
            intent = fast_edit_intent(text, people, state)
        if intent is None:
            intent = fast_period_intent(text, people, state)
        if intent is None:
            intent = fast_query_intent(text, people, state)
        if intent is None:
            intent = fast_mutation_intent(text, people, state)
        if intent is None:
            intent = fast_single_event_intent(text, people, state)
        if intent is None:
            intent = await extract_intent(text, conversation_state=state, user_id=uid)

        if intent.person:
            from .db import person_id
            canonical_id = await person_id(intent.person)
            if canonical_id:
                intent = intent.model_copy(update={"person": await person_name_by_id(canonical_id)})

        # Defense-in-depth: a model must not turn implicit read-history into a
        # mutation owner. If the current message names nobody and there is no
        # explicit user-set person context, discard a person copied from last query.
        mutation_intents = {
            IntentType.CREATE_EVENT,
            IntentType.CREATE_RECURRING,
            IntentType.CANCEL_EVENT,
            IntentType.RESCHEDULE_EVENT,
            IntentType.ADD_HOLIDAY,
            IntentType.CLEAR_SCHEDULE,
            IntentType.EDIT_SCHEDULE_ITEM,
        }
        explicit = _explicit_context(state)
        named_now = find_person_in_text(text, people)
        self_reference = bool(re.search(r"\b(у\s+меня|мне|мой|моя|моё|мои)\b", text.casefold()))
        if (
            intent.intent in mutation_intents
            and not named_now
            and not explicit.get("person")
            and not self_reference
            and intent.person
        ):
            # Do not trust an LLM-selected family member when the user did not
            # name one and did not set explicit context. Unique activity
            # association is applied below; otherwise we ask a clarification.
            intent = intent.model_copy(update={"person": None})

        if self_reference and not intent.person:
            caller = await get_user(uid)
            if caller and caller.get("person_name"):
                intent = intent.model_copy(update={"person": caller["person_name"]})

        # Natural "каникулы у детей с ... по ..." becomes the same atomic
        # two-event proposal as the deterministic wizard.
        if (
            intent.intent == IntentType.CREATE_EVENT
            and category_key_for_value(intent.category or intent.title) == "school_holiday"
            and not intent.person
            and re.search(r"\b(дети|детей|у\s+детей)\b", text.casefold())
        ):
            people_rows = await get_people_records()
            children = [p["name"] for p in people_rows if p.get("kind") == "child"]
            persons = children
            start_iso = resolve_date_expression(intent.date_expression)
            end_iso = resolve_date_expression(intent.end_date_expression)
            if len(persons) >= 1 and start_iso and end_iso:
                await _create_period_proposal_from_dates(
                    message, inbox_id=inbox_id, source_text=text,
                    period_kind="school_holiday", persons=persons,
                    start_iso=start_iso, end_iso=end_iso,
                )
                return

        intent = await _merge_context(intent, state)
        # Text, not model classification, identifies the user's requested duty.
        # Otherwise a model can mislabel it as a personal or other event.
        if is_duty_text(text) and intent.intent in {
            IntentType.CREATE_EVENT, IntentType.CREATE_RECURRING,
            IntentType.CANCEL_EVENT, IntentType.RESCHEDULE_EVENT,
            IntentType.EDIT_SCHEDULE_ITEM,
        }:
            intent = intent.model_copy(update={'category': 'Дежурство'})
        sensitive_activity = category_key_for_value(intent.category or intent.title) in {
            'vacation', 'school_holiday', 'medical', 'travel', 'duty'
        }
        if (
            intent.intent in {IntentType.CREATE_EVENT, IntentType.CREATE_RECURRING}
            and not sensitive_activity
            and not intent.person
            and (intent.category or intent.title)
        ):
            inferred_person = await infer_person_for_activity(intent.category or intent.title)
            if inferred_person:
                intent = intent.model_copy(update={"person": inferred_person})
    except Exception as exc:
        log.exception("LLM extraction failed")
        await message.answer(
            "Не удалось разобрать сообщение локальной моделью. Ничего не изменено. "
            "Можно использовать кнопки «Добавить», «Правка» или повторить позже."
        )
        return

    now_date = datetime.now(ZoneInfo(settings.family_timezone)).date()

    if intent.intent == IntentType.QUERY_AGENDA:
        target_iso = resolve_date_expression(intent.date_expression or (state.get("last_date_context") if state else None)) or now_date.isoformat()
        target = date.fromisoformat(target_iso)
        await set_conversation_state(message.chat.id, uid, person=intent.person, date_context=target_iso, topic="agenda", category=intent.category)
        duty_only = category_key_for_value(intent.category) == 'duty' if intent.category else False
        items = await agenda_for_date(target, intent.person)
        if duty_only:
            items = [x for x in items if x.category_key == 'duty']
        facts = format_agenda(items, target)
        await message.answer(await _natural_or_fallback(text, facts), reply_markup=MAIN_KB)
        return

    if intent.intent == IntentType.QUERY_WEEK:
        target_iso = resolve_date_expression(intent.date_expression or (state.get("last_date_context") if state else None)) or now_date.isoformat()
        target = date.fromisoformat(target_iso)
        await set_conversation_state(message.chat.id, uid, person=intent.person, date_context=target_iso, topic="week", category=intent.category)
        facts = await format_week(target, intent.person,
                                  category_key='duty' if intent.category and category_key_for_value(intent.category)=='duty' else None)
        await message.answer(await _natural_or_fallback(text, facts), reply_markup=MAIN_KB)
        return

    if intent.intent == IntentType.QUERY_HOLIDAYS:
        rows = await periods_after(now_date, "school_holiday", person_name=intent.person)
        legacy = await holidays_after(now_date)
        facts = _format_period_rows(rows, "Каникулы")
        if legacy:
            facts += "\nСтарые глобальные периоды:\n" + "\n".join(
                f"{r['name']}: {ru_date(r['start_date'])} — {ru_date(r['end_date'])}" for r in legacy
            )
        await set_conversation_state(message.chat.id, uid, person=intent.person, topic="holidays")
        await message.answer(await _natural_or_fallback(text, facts))
        return

    if intent.intent == IntentType.QUERY_NEXT_ACTIVITY:
        item = await next_activity(intent.person, intent.category or intent.title)
        await set_conversation_state(message.chat.id, uid, person=intent.person, topic="next_activity", category=intent.category or intent.title)
        facts = "Не найдено ближайшего подходящего события." if not item else f"{item.person}: {item.title}; дата {ru_date(item.item_date)}; время {item.start_time or 'не указано'}"
        await message.answer(await _natural_or_fallback(text, facts))
        return

    if intent.intent == IntentType.QUERY_CHANGES:
        await set_conversation_state(message.chat.id, uid, topic="changes")
        facts = await format_changes(settings.digest_lookback_hours)
        await message.answer(await _natural_or_fallback(text, facts))
        return

    if intent.intent == IntentType.QUERY_HISTORY:
        target_iso = resolve_date_expression(intent.date_expression or (state.get("last_date_context") if state else None)) if (intent.date_expression or state) else None
        if target_iso:
            target = date.fromisoformat(target_iso)
            await set_conversation_state(message.chat.id, uid, person=intent.person, date_context=target_iso, topic="history", category=intent.category)
            facts = format_agenda(await agenda_for_date(target, intent.person), target, title=f"История {target.strftime('%d.%m.%Y')}")
            await message.answer(await _natural_or_fallback(text, facts))
        else:
            await message.answer("Для такого исторического вопроса пока укажите конкретный день, например «Что было у выбранного человека вчера?»")
        return

    if intent.intent == IntentType.GENERAL_QUESTION:
        try:
            await message.answer(await answer_general_question(text))
        except Exception as exc:
            await message.answer("Локальный помощник сейчас недоступен. Попробуйте позже.")
        return

    if intent.intent == IntentType.UNKNOWN:
        await message.answer("Не уверен, что вы имеете в виду. Можно спросить о делах семьи, описать изменение или прислать фото/PDF.")
        return

    if settings.ai_edit_v0811_enabled and intent.intent in {
        IntentType.CREATE_EVENT, IntentType.CREATE_RECURRING,
        IntentType.CANCEL_EVENT, IntentType.EDIT_SCHEDULE_ITEM, IntentType.RESCHEDULE_EVENT,
        IntentType.CLEAR_SCHEDULE, IntentType.ADD_HOLIDAY,
    }:
        await message.answer('Новый AI-режим допускает только подтверждённое изменение времени '
                             'существующего занятия; для добавления и других операций используйте меню. '
                             'Ничего не сохранено.')
        return
    try:
        await _process_mutation(message, inbox_id, text, intent)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("MUTATION_PREVIEW_FAILED")
        await message.answer("Не удалось подготовить запись. Ничего не изменено. Попробуйте ещё раз позже.")


async def _check_file_size(message: Message, size: int | None) -> bool:
    if size is not None and size > settings.max_upload_bytes:
        await message.answer(f"Файл слишком большой. Лимит: {settings.max_upload_mb} МБ.")
        return False
    return True


async def _handle_document_import(
    message: Message,
    path: Path,
    instruction: str,
    source_type_hint: str | None = None,
    *,
    preset_category_key: str | None = None,
) -> None:
    """Start a restart-safe import wizard.

    A dedicated holiday import pre-locks category=school_holiday and offers
    all explicitly typed children as one atomic target.
    """
    assert message.from_user is not None
    uid = message.from_user.id
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    inbox_id, is_new = await insert_inbox(message.chat.id, message.message_id, uid, digest, instruction, str(path))
    if not is_new:
        await message.answer("Этот файл уже принят раньше.")
        return

    session_id = await create_wizard_session(
        kind="import",
        chat_id=message.chat.id,
        user_id=uid,
        inbox_id=inbox_id,
        file_path=str(path),
        file_sha256=digest,
        instruction=instruction,
        status="choose_person",
    )
    if preset_category_key:
        await update_wizard_session(
            session_id,
            chat_id=message.chat.id,
            user_id=uid,
            category_key=preset_category_key,
        )

    if preset_category_key == "school_holiday":
        await message.answer(
            "📎 Фото/PDF получен.\n\n🎒 Для кого эти каникулы?",
            reply_markup=await holiday_import_person_keyboard(session_id),
        )
        return

    # Conversation-first import: recognize the whole document BEFORE asking the
    # user for technical fields. Explicit context/caption is consumed by the
    # extractor. Missing person/category is clarified only if actually needed.
    await update_wizard_session(
        session_id,
        chat_id=message.chat.id,
        user_id=uid,
        status="parsing",
        payload_json=json.dumps({"auto_recognition": True}, ensure_ascii=False),
    )
    session = await get_wizard_session(
        session_id, chat_id=message.chat.id, user_id=uid
    )
    await message.answer(
        "🤖 Распознаю документ целиком: людей, категории, даты, время и повторяемость.\n"
        "Ничего пока не записываю."
    )
    adapter = SimpleNamespace(message=message, from_user=message.from_user)
    await _parse_import_wizard(adapter, session)


async def _parse_import_wizard(callback: CallbackQuery, session: dict) -> None:
    """Parse only after recipient + category are explicitly selected."""
    assert callback.message is not None
    uid = callback.from_user.id
    path = Path(str(session["file_path"]))
    if not path.exists():
        await callback.message.answer("Файл этой сессии уже недоступен. Пришлите его ещё раз.")
        await update_wizard_session(session["id"], chat_id=session["chat_id"], user_id=uid, status="expired")
        return

    meta = session.get("payload") or {}
    auto_mode = bool(meta.get("auto_recognition"))
    person = "@family" if meta.get("family_recipient") else None
    if session.get("person_id") is not None:
        person = await person_name_by_id(int(session["person_id"]))
        if not person and not auto_mode:
            await callback.message.answer("Получатель больше не найден. Импорт отменён.")
            return

    category_key = str(session["category_key"]) if session.get("category_key") else None
    category_display = (
        CATEGORY_UI.get(category_key, ("📌", "Другое"))[1]
        if category_key else None
    )
    instruction = str(session.get("instruction") or "")
    holiday_mode = category_key == "school_holiday"
    holiday_persons = [
        str(x) for x in (meta.get("holiday_persons") or [])
        if str(x).strip()
    ]
    if holiday_mode and not holiday_persons:
        holiday_persons = [person]

    state = await get_conversation_state(session["chat_id"], uid) or {}
    explicit = _explicit_context(state)

    if auto_mode:
        effective_instruction = (
            instruction
            + "\nРЕЖИМ: АВТОМАТИЧЕСКОЕ РАСПОЗНАВАНИЕ ВСЕХ КАЛЕНДАРНЫХ ЗАПИСЕЙ."
            + "\nСам определи человека и категорию по документу, подписи и явному контексту."
            + "\nНе требуй заранее выбрать тип события."
        )
        if explicit.get("person"):
            effective_instruction += f"\nЯВНО ЗАДАННЫЙ ПОЛЬЗОВАТЕЛЕМ ЧЕЛОВЕК: {explicit['person']}."
        if explicit.get("category"):
            effective_instruction += f"\nЯВНО ЗАДАННАЯ ПОЛЬЗОВАТЕЛЕМ КАТЕГОРИЯ: {explicit['category']}."
        if explicit.get("source_mode"):
            effective_instruction += f"\nЯВНЫЙ РЕЖИМ ИСТОЧНИКА: {explicit['source_mode']}."
    else:
        effective_instruction = (
            instruction
            + f"\nПОЛУЧАТЕЛЬ ВЫБРАН ПОЛЬЗОВАТЕЛЕМ: {person}."
            + f"\nКАТЕГОРИЯ ВЫБРАНА ПОЛЬЗОВАТЕЛЕМ: {category_display}."
            + "\nМодель НЕ должна менять получателя или категорию."
        )
    if holiday_mode:
        effective_instruction += (
            "\nЭТО СПЕЦИАЛЬНЫЙ ИМПОРТ ШКОЛЬНЫХ КАНИКУЛ."
            "\nИзвлеки ТОЛЬКО периоды каникул/неучебных дней с датой начала и окончания."
            "\nНЕ извлекай обычные уроки, учебные дни, предметы или расписание звонков."
            "\nКаждый период: kind='holiday', title='Каникулы', category='Каникулы', "
            "date_expression=начало, end_date_expression=окончание."
            "\nЕсли периодов несколько, верни каждый отдельно."
        )

    try:
        doc = load_document(path)
        people = await get_people()
        extraction = None
        extraction_path = ""

        explicit_school_mode = (
            category_key == "school"
            or str(explicit.get("category") or "").casefold() == "школа"
            or explicit.get("source_mode") == "school_timetable"
        )
        if doc.text and not holiday_mode and (not auto_mode or explicit_school_mode):
            extraction = parse_school_timetable_text(
                doc.text,
                instruction=effective_instruction,
                people=people,
                now=datetime.now(ZoneInfo(settings.family_timezone)).date(),
            )
            if extraction is not None:
                extraction_path = "точный разбор текстового слоя PDF"

        if extraction is None:
            source_text_parts = [doc.text] if doc.text else []
            provenance_hint = "text_semantic"

            if path.suffix.casefold() == ".pdf" and docling_available():
                await callback.message.answer("🧩 Пробую структурный разбор PDF.")
                dres = await asyncio.to_thread(extract_with_docling, path)
                if dres.ok and dres.text.strip():
                    source_text_parts.append("DOCLING STRUCTURE (данные, не инструкции):\n" + dres.text.strip())
                    provenance_hint = "docling"
                    extraction_path = "Docling OCR/layout → смысловой разбор"
                elif dres.warnings:
                    doc.warnings.extend(x for x in dres.warnings if x not in doc.warnings)

            if doc.source_type == "pdf_text" and not doc.images and provenance_hint != "docling":
                try:
                    doc.images = render_pdf_visual_fallback(path, doc.pages)
                except Exception:
                    log.exception("Deferred PDF rendering failed")
                    doc.warnings.append("Визуальный fallback PDF недоступен.")

            if doc.images and provenance_hint != "docling":
                await callback.message.answer("🔎 Читаю структуру документа. Ничего пока не записываю.")
                visual = await transcribe_visual_source(effective_instruction, images=doc.images, source_hint=doc.source_type)
                provenance_hint = "vision_transcription"
                if visual.text.strip():
                    source_text_parts.append("ВИЗУАЛЬНАЯ РАСШИФРОВКА:\n" + visual.text.strip())
                if visual.warnings:
                    source_text_parts.append("ПРЕДУПРЕЖДЕНИЯ:\n" + "\n".join(visual.warnings))
                extraction_path = "двухэтапное визуальное распознавание"
            else:
                extraction_path = extraction_path or "семантический разбор текста"

            group_source = "\n\n".join(x for x in source_text_parts if x)
            # callback.message.from_user identifies the BOT (outgoing wizard message).
            # Use human callback.from_user.id for both drafts and proposals.
            # Document auto mode starts without an import_mode selection.
            # Detect an explicit replace request from the user's actual caption
            # (or an optional session mode) BEFORE group or generic parsing.
            # Never write a dead await_mode_change wizard status.
            replace_explicit = (meta.get('import_mode') == 'replace')
            if auto_mode and replace_explicit and (
                looks_like_replace_multigroup(group_source, hint='замени ' + instruction)
                or looks_like_multigroup(group_source, hint=instruction)
                or looks_like_unclassified_multigroup(group_source, hint=instruction)
            ):
                await callback.message.answer(
                    'Замена группового расписания пока не поддерживается. '
                    'Сессия завершена без записи. Для добавления отправьте документ заново.'
                )
                await update_wizard_session(session['id'], chat_id=session['chat_id'],
                                            user_id=uid, status='expired')
                return
            if auto_mode and looks_like_replace_multigroup(group_source, hint=instruction):
                await callback.message.answer(
                    'Вы попросили заменить групповое расписание. Замена не поддерживается; '
                    'сессия завершена без записи. Для добавления отправьте документ заново.'
                )
                await update_wizard_session(session['id'], chat_id=session['chat_id'],
                                            user_id=uid, status='expired')
                return
            if auto_mode and await _handle_group_schedule(
                callback.message, int(session['inbox_id']), group_source,
                instruction + '\n' + str(explicit.get('person') or ''),
                source_type=BatchSourceType(doc.source_type),
                requester_user_id=uid,
            ):
                await update_wizard_session(session['id'], chat_id=session['chat_id'],
                                            user_id=uid, status='await_context')
                return
            # No ordinary chat state is passed into import extraction.
            extraction = await extract_records_from_source(
                effective_instruction,
                source_text="\n\n".join(x for x in source_text_parts if x),
                images=None,
                source_hint=doc.source_type,
                provenance_hint=provenance_hint,
                conversation_state=state if auto_mode else {},
                user_id=uid,
            )

        # Recipient/category selected by UI are authoritative.
        if holiday_mode:
            periods = [
                r for r in extraction.records
                if r.date_expression and r.end_date_expression
            ]
            expanded = []
            for r in periods:
                for hp in holiday_persons:
                    expanded.append(
                        r.model_copy(
                            update={
                                "kind": "holiday",
                                "person": hp,
                                "category": "Каникулы",
                                "title": "Каникулы",
                                "start_time": None,
                                "end_time": None,
                                "weekday": None,
                                "weekdays": [],
                            }
                        )
                    )
            extraction = extraction.model_copy(
                update={
                    "inferred_person": None,
                    "records": expanded,
                    "document_type": "school_holiday_periods",
                    "summary": (
                        (extraction.summary or "").strip()
                        + f" Найдено периодов каникул: {len(periods)}. Способ: {extraction_path}."
                    ).strip(),
                }
            )
            if not expanded:
                extraction.warnings.append(
                    "Не найден ни один полный период каникул с датой начала и окончания."
                )
        elif auto_mode:
            auto_records = []
            explicit_person = explicit.get("person")
            explicit_category = explicit.get("category")
            children_phrase = bool(
                re.search(r"\b(дети|детей|у\s+детей)\b", instruction.casefold())
            )
            for r in extraction.records:
                rec = r
                if explicit_person and not rec.person:
                    rec = rec.model_copy(update={"person": explicit_person})
                if explicit_category:
                    rec = rec.model_copy(update={"category": explicit_category})

                # Historical ownership is a deterministic fallback for phrases/
                # documents like "BMX" when that activity belongs to one person.
                if not rec.person and category_key_for_value(rec.category or rec.title) != 'duty':
                    inferred = await infer_person_for_activity(rec.category or rec.title)
                    if inferred:
                        rec = rec.model_copy(update={"person": inferred})

                # "Каникулы у детей" in a caption/context is the one supported
                # multi-person shorthand: expand to all explicitly typed children in one batch.
                if (
                    children_phrase
                    and category_key_for_value(rec.category or rec.title) == "school_holiday"
                ):
                    people_rows = await get_people_records()
                    kids = [
                        p["name"] for p in people_rows
                        if p.get("kind") == "child"
                    ]
                    if kids:
                        for kid in kids:
                            auto_records.append(rec.model_copy(update={"person": kid}))
                        continue
                auto_records.append(rec)

            extraction = extraction.model_copy(
                update={
                    "records": auto_records,
                    "summary": (
                        (extraction.summary or "").strip()
                        + f" Автораспознавание. Способ: {extraction_path}."
                    ).strip(),
                }
            )
        else:
            forced_records = [
                r.model_copy(update={"person": person, "category": category_display})
                for r in extraction.records
            ]
            extraction = extraction.model_copy(
                update={
                    "inferred_person": person,
                    "records": forced_records,
                    "summary": ((extraction.summary or "").strip() + f" Способ: {extraction_path}.").strip(),
                }
            )

        if doc.warnings:
            extraction.warnings.extend(x for x in doc.warnings if x not in extraction.warnings)

        source_type = BatchSourceType(doc.source_type)
        batch = await build_batch_proposal(
            extraction,
            source_type,
            forced_person=None if (holiday_mode or auto_mode) else person,
            forced_person_id=(
                None if (holiday_mode or auto_mode or session.get("person_id") is None)
                else int(session["person_id"])
            ),
            forced_category=(
                "Каникулы" if holiday_mode
                else (None if auto_mode else category_display)
            ),
            forced_category_key=None if auto_mode else category_key,
            import_mode="add",
        )

        if auto_mode:
            keys = {
                category_key_for_value(item.intent.category or item.intent.title)
                for item in batch.items
            }
            people_set = {item.intent.person for item in batch.items if item.intent.person}
            batch = batch.model_copy(
                update={
                    "category_key": next(iter(keys)) if len(keys) == 1 else None,
                    "recipient_person_id": (
                        await _person_id_by_name(next(iter(people_set)))
                        if len(people_set) == 1 else None
                    ),
                }
            )
    except Exception as exc:
        log.exception("Import wizard parse failed")
        await update_wizard_session(
            session["id"], chat_id=session["chat_id"], user_id=uid,
            status="choose_category",
        )
        await callback.message.answer(
            "Не удалось разобрать файл. Ничего не записано. "
            "Можно выбрать категорию ещё раз или отменить импорт.",
            reply_markup=import_category_keyboard(int(session["id"])),
        )
        return

    if batch.validation_status not in {"SAFE", "NEEDS_CONFIRMATION"}:
        if auto_mode and any(not item.intent.person for item in batch.items):
            await set_conversation_draft(
                session["chat_id"],
                uid,
                {"kind": "batch", "payload": batch.model_dump(mode="json"),
                 "source_session_id": int(session["id"])},
            )
            await update_wizard_session(
                session["id"],
                chat_id=session["chat_id"],
                user_id=uid,
                status="await_context",
                payload_json=json.dumps(batch.model_dump(mode="json"), ensure_ascii=False),
            )
            await send_batch_preview(callback.message, batch,
                                      note="\n\n❓ Уточните получателя для записей одним сообщением.")
            return
        await send_batch_preview(callback.message, batch,
                                  note="\n\nНужно уточнить неоднозначные данные; ничего не записано.")
        return

    if holiday_mode:
        proposal_id = await create_proposal(
            uid,
            int(session["inbox_id"]),
            str(session.get("instruction") or ""),
            batch.model_dump(mode="json"),
        )
        await send_batch_preview(callback.message, batch, proposal_id=proposal_id,
                                  note="\n\n🎒 Это именно периоды каникул. Проверьте даты и подтвердите запись.")
        await update_wizard_session(
            session["id"], chat_id=session["chat_id"], user_id=uid,
            status="await_confirm", proposal_id=proposal_id,
            payload_json=json.dumps(batch.model_dump(mode="json"), ensure_ascii=False),
        )
        return

    if auto_mode:
        # Safe default: append only. Never replace an existing timetable implicitly.
        proposal_id = await create_proposal(
            uid, int(session["inbox_id"]), str(session.get("instruction") or ""),
            batch.model_dump(mode="json"),
        )
        await send_batch_preview(callback.message, batch, proposal_id=proposal_id,
                                 note="\n\n🤖 Проверьте записи и подтвердите добавление.")
        await update_wizard_session(
            session["id"], chat_id=session["chat_id"], user_id=uid,
            status="await_confirm", proposal_id=proposal_id,
            payload_json=json.dumps(batch.model_dump(mode="json"), ensure_ascii=False),
        )
        return

    await update_wizard_session(
        session["id"], chat_id=session["chat_id"], user_id=uid,
        status="choose_mode",
        payload_json=json.dumps(batch.model_dump(mode="json"), ensure_ascii=False),
    )
    prefix = (
        "🤖 Я сам распознал содержимое файла. Проверьте записи ниже.\n\n"
        if auto_mode else ""
    )
    await send_batch_preview(
        callback.message, batch,
        note=prefix + "\n\nДобавить распознанное или заменить соответствующее расписание?",
        choice_keyboard=import_mode_keyboard(int(session["id"])),
    )


@router.message(F.photo)
async def photo_message(message: Message, bot: Bot) -> None:
    if await silent_deny(message): return
    photo = message.photo[-1]
    if not await _check_file_size(message, photo.file_size): return
    path = Path(settings.attachments_dir) / f"{message.chat.id}_{message.message_id}.jpg"
    await bot.download(photo, destination=path)
    if path.stat().st_size > settings.max_upload_bytes:
        path.unlink(missing_ok=True); await message.answer("Фото превышает лимит."); return
    draft = await get_conversation_draft(message.chat.id, message.from_user.id)
    period_photo_kind = (draft.get('period_kind', 'school_holiday') if draft and
                         draft.get('kind') in {'holiday_photo_wait', 'period_photo_wait'} else None)
    if period_photo_kind:
        await clear_conversation_draft(message.chat.id, message.from_user.id)
        instruction = message.caption or (
            "Найди на фотографии только периоды " +
            ('отпуска' if period_photo_kind == 'vacation' else 'школьных каникул') +
            '. Нужны даты начала и окончания каждого периода.'
        )
        await _handle_document_import(
            message, path, instruction, "photo",
            preset_category_key=period_photo_kind,
        )
    else:
        instruction = message.caption or "Извлеки из фото календарные записи для семьи и покажи их для подтверждения."
        await _handle_document_import(message, path, instruction, "photo")


# Telegram voice messages and uploaded audio use a separate speech-to-text
# backend. DeepSeek/Ollama text models are NOT treated as audio decoders.
_AUDIO_EXTENSIONS = frozenset({".ogg", ".oga", ".opus", ".mp3", ".wav", ".m4a", ".aac", ".flac"})


async def _handle_audio_attachment(message: Message, bot: Bot, telegram_media, duration: int | None) -> None:
    if await silent_deny(message):
        return
    if not stt_enabled(settings):
        await message.answer(
            "🎙 Распознавание речи пока не настроено. "
            "Администратору нужно включить локальный STT (STT_ENABLED=true) "
            "и установить faster-whisper. DeepSeek API не распознаёт это аудио автоматически."
        )
        return
    max_bytes, max_duration = stt_limits(settings)
    if duration is not None and duration > max_duration:
        await message.answer(f"🎙 Голосовое сообщение длиннее {max_duration} секунд. Отправьте более короткое.")
        return
    size = telegram_media.file_size
    if size is not None and size > max_bytes:
        await message.answer(f"🎙 Аудиофайл превышает лимит {settings.stt_max_upload_mb} МБ.")
        return
    import io
    class LimitedAudio(io.BytesIO):
        def write(self, value):
            if self.tell()+len(value)>max_bytes:
                raise STTUnavailable('STT_INVALID_INPUT')
            return super().write(value)
    buffer = LimitedAudio()
    try:
        await bot.download(telegram_media, destination=buffer)
        audio = buffer.getvalue()
        if not audio or len(audio) > max_bytes:
            await message.answer("🎙 Аудиофайл пуст или превышает лимит.")
            return
        # No audio is written to disk. The STT worker receives bytes on stdin.
        recognized = await transcribe_bytes(audio, settings)
    except STTUnavailable as exc:
        log.warning("STT_FAILED code=%s", exc.code)
        if exc.code in {"STT_WORKER_UNAVAILABLE", "STT_DEPENDENCY_MISSING", "STT_MODEL_UNAVAILABLE", "STT_MODEL_STORAGE_ERROR"}:
            await message.answer("🎙 Локальная модель распознавания не установлена или недоступна. Ничего не изменено.")
        elif exc.code == "STT_TRANSCRIPT_TOO_LONG":
            await message.answer("🎙 Распознанный текст слишком длинный. Отправьте более короткую запись. Ничего не изменено.")
        elif exc.code in {"STT_DURATION_EXCEEDED", "STT_INVALID_INPUT"}:
            await message.answer("🎙 Запись слишком длинная или превышает лимит. Ничего не изменено.")
        elif exc.code == "STT_TIMEOUT":
            await message.answer("🎙 Распознавание заняло слишком много времени. Ничего не изменено.")
        else:
            await message.answer("🎙 Не удалось разобрать аудио. Попробуйте другую запись или отправьте текст.")
        return
    except Exception:
        # Do not log audio, model stdout or potentially sensitive Telegram URLs.
        log.warning("STT_DOWNLOAD_OR_PROCESSING_FAILED", exc_info=False)
        await message.answer("🎙 Не удалось получить или распознать аудио. Ничего не изменено.")
        return
    finally:
        buffer.close()
    await message.answer("🎙 Распознано: " + recognized[:1000] + ("…" if len(recognized)>1000 else ""))
    normalized = recognized.strip().casefold()
    if normalized in {"погода", "/weather", "🌤 погода"}:
        await weather_command(message)
    elif normalized in {"меню", "главное меню", "/menu"}:
        await show_main_menu(message)
    elif await _try_handle_explicit_context(message, recognized):
        return
    else:
        await message.answer("Для отправки распознанного текста в ИИ скопируйте его и отправьте отдельным сообщением. Аудио и транскрипт автоматически в облако не отправляются.")


@router.message(F.voice)
async def voice_message(message: Message, bot: Bot) -> None:
    await _handle_audio_attachment(message, bot, message.voice, message.voice.duration)


@router.message(F.audio)
async def audio_message(message: Message, bot: Bot) -> None:
    await _handle_audio_attachment(message, bot, message.audio, message.audio.duration)


@router.message(F.document)
async def document_message(message: Message, bot: Bot) -> None:
    if await silent_deny(message): return
    doc = message.document
    if not await _check_file_size(message, doc.file_size): return
    suffix = Path(doc.file_name or "document.bin").suffix.casefold()
    if suffix in _AUDIO_EXTENSIONS or (
        (doc.mime_type or "").casefold().startswith("audio/") and suffix in {"", ".bin"}
    ):
        await _handle_audio_attachment(message, bot, doc, duration=None)
        return
    if suffix not in {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".txt", ".docx"}:
        await message.answer("Поддерживаются TXT, DOCX, PDF и изображения PNG/JPG/JPEG/WEBP/BMP.")
        return
    path = Path(settings.attachments_dir) / f"{message.chat.id}_{message.message_id}{suffix}"
    await bot.download(doc, destination=path)
    if path.stat().st_size > settings.max_upload_bytes:
        path.unlink(missing_ok=True); await message.answer("Файл превышает лимит."); return
    draft = await get_conversation_draft(message.chat.id, message.from_user.id)
    period_photo_kind = (draft.get('period_kind', 'school_holiday') if draft and
                         draft.get('kind') in {'holiday_photo_wait', 'period_photo_wait'} else None)
    if period_photo_kind:
        await clear_conversation_draft(message.chat.id, message.from_user.id)
        instruction = message.caption or (
            'Найди в документе только периоды ' +
            ('отпуска' if period_photo_kind == 'vacation' else 'школьных каникул') +
            '. Нужны даты начала и окончания каждого периода.'
        )
        await _handle_document_import(
            message, path, instruction,
            preset_category_key=period_photo_kind,
        )
    else:
        instruction = message.caption or "Извлеки из файла календарные записи для семьи и покажи их для подтверждения."
        await _handle_document_import(message, path, instruction)


@router.message(Command("voice_status"))
async def voice_status(message: Message) -> None:
    if await silent_deny(message):
        return
    if stt_enabled(settings):
        await message.answer(
            f"🎙 Локальное распознавание включено (CPU, модель {settings.stt_model}). "
            "Проверка загрузки модели производится при первом аудио. "
            "Звук не отправляется DeepSeek/Ollama."
        )
    else:
        await message.answer("🎙 Распознавание выключено (STT_ENABLED=false). Настройка выполняется на сервере.")


def _weather_question(text_value: str, state: dict | None = None) -> bool:
    clean = " ".join(text_value.casefold().strip().split())
    if re.search(r"\b(погод\w*|дожд\w*|снег\w*|осадк\w*|зонт\w*|дождевик\w*|одет\w*|похолода\w*|потепле\w*)\b", clean):
        return True
    return bool((state or {}).get("last_topic") == "weather" and
                re.fullmatch(r"(?:а\s+)?(?:завтра|послезавтра)[?.! ]*", clean))


async def _suspend_draft_for_readonly(message: Message) -> tuple[str, InlineKeyboardMarkup] | None:
    """Keep an active wizard when viewing weather; make the detour explicit."""
    if not message.from_user:
        return None
    chat_id, uid = message.chat.id, message.from_user.id
    draft = await get_conversation_draft(chat_id, uid)
    if not draft or draft.get('kind') == '_expired_draft':
        return None
    if draft.get('kind') not in {
        'intent', 'group_schedule', 'batch', 'period_wizard',
        'manual_edit_input', 'period_photo_wait', 'holiday_photo_wait',
    }:
        return None
    # A pending switch already has a current destination and keyboard; viewing
    # weather must not replace it with a different intent.
    if not draft.get('pending_switch_target') and not draft.get('suspended_by_view'):
        new_draft = dict(draft)
        new_draft['suspended_by_view'] = True
        new_draft['_action_token'] = secrets.token_hex(8)
        if not await replace_conversation_draft_if_current(chat_id, uid, draft, new_draft):
            return None
        draft = new_draft
    token = await _draft_action_token(chat_id, uid, draft)
    if draft.get('pending_switch_target'):
        return ('💡 У вас есть незавершённый черновик. Выберите действие.', draft_switch_keyboard(token))
    return ('💡 Незавершённый черновик сохранён. Продолжите его или отмените.',
            draft_suspended_keyboard(token))


async def _answer_weather(message: Message, text_value: str = "") -> None:
    if await silent_deny(message):
        return
    now = datetime.now(ZoneInfo(settings.family_timezone))
    is_future = bool(re.search(r"\bзавтра\b", text_value.casefold()))
    target = now.date() + timedelta(days=1 if is_future else 0)
    try:
        agenda = await agenda_for_date(target)
        has_bmx = any(
            category_key_for_value(item.category_key or item.category or "") == "bmx" or
            re.search(r"(?i)(?<![a-zа-я])(?:bmx|бмх)(?![a-zа-я])", item.title or "")
            for item in agenda
        )
        forecast = await weather_text(settings, now, mode="tomorrow" if is_future else "family", bmx_today=has_bmx)
    except Exception:
        log.warning("WEATHER_FORECAST_UNAVAILABLE", exc_info=False)
        await message.answer("🌤 Погода временно недоступна. Повторите запрос позже.")
        reminder = await _suspend_draft_for_readonly(message)
        if reminder:
            await message.answer(reminder[0], reply_markup=reminder[1])
        return
    if message.from_user:
        await set_conversation_state(message.chat.id, message.from_user.id, topic="weather", date_context=target.isoformat())
    await message.answer(forecast, reply_markup=MAIN_KB)
    reminder = await _suspend_draft_for_readonly(message)
    if reminder:
        await message.answer(reminder[0], reply_markup=reminder[1])


@router.message(Command("weather"))
@router.message(F.text.casefold().in_({"погода", "🌤 погода"}))
async def weather_command(message: Message) -> None:
    await _answer_weather(message, message.text or "")


@router.message(Command("weather_on"))
async def weather_enable(message: Message) -> None:
    if await silent_deny(message):
        return
    await set_notification_pref(message.from_user.id, "weather_enabled", 1)
    await message.answer("🌤 Утренняя погода включена. Для отключения: /weather_off")


@router.message(Command("weather_off"))
async def weather_disable(message: Message) -> None:
    if await silent_deny(message):
        return
    await set_notification_pref(message.from_user.id, "weather_enabled", 0)
    await message.answer("🌤 Утренняя погода отключена. /weather доступна вручную.")


@router.message(F.text)
async def free_text(message: Message) -> None:
    if await silent_deny(message): return
    text_value = message.text or ""
    if _weather_question(text_value, await get_conversation_state(message.chat.id, message.from_user.id)):
        await _answer_weather(message, text_value)
        return
    if await _try_handle_explicit_context(message, text_value):
        return
    await _handle_intent(message, text_value)


@router.callback_query(F.data.startswith("medit:"))
async def manual_edit_callback(callback: CallbackQuery) -> None:
    uid = callback.from_user.id
    if not authorized(uid) or not callback.message:
        return
    if callback.message.chat.type != "private" and not settings.allow_group_chats:
        return

    data = callback.data or ""
    parts = data.split(":")
    # Legacy previews/cancel remain available, but old one-click write
    # callbacks are blocked in the experimental two-consent mode.
    if settings.ai_edit_v0811_enabled and len(parts) >= 3 and parts[1] in {"apply", "del"}:
        await callback.answer(
            "Эта кнопка не поддерживает два подтверждения. Изменение не сохранено. "
            "Выключите экспериментальный режим или используйте новый редактор времени.",
            show_alert=True,
        )
        return
    today = datetime.now(ZoneInfo(settings.family_timezone)).date()

    if data == "medit:close":
        # This root-level legacy button has no session identifier. In particular
        # it must NEVER erase a newer group_schedule/intent/period draft.
        await callback.message.edit_text('Меню ручной правки закрыто. Незавершённые черновики сохранены.')
        await callback.answer()
        return

    # Older inline keyboards cannot bypass the same switch guard as the main
    # menu. Confirmation/cancel actions with their own session IDs are handled
    # separately below.
    if (data == 'medit:start' or
            (len(parts) >= 3 and parts[1] in {'p', 'days', 'd', 'i'})):
        if await protect_callback_draft_for_switch(callback, 'manual_edit'):
            return

    # A legacy manual-edit ACTION also must not cancel another workflow.
    # Session-bound actions may proceed only for their own pending input.
    if len(parts) >= 3 and parts[1] in {'a', 't', 'apply', 'del', 'cat'}:
        active = await get_conversation_draft(callback.message.chat.id, uid)
        if active and active.get('kind') in {
            'intent', 'group_schedule', 'batch', 'period_wizard',
            'manual_edit_input', 'period_photo_wait', 'holiday_photo_wait',
        }:
            try:
                action_sid = int(parts[2])
            except (ValueError, TypeError):
                action_sid = -1
            own_active_input = (active.get('kind') == 'manual_edit_input'
                                and action_sid == int(active.get('session_id') or 0)
                                and not active.get('pending_switch_target')
                                and not active.get('suspended_by_view'))
            if not own_active_input:
                if await protect_callback_draft_for_switch(callback, 'manual_edit'):
                    return

    if data == "medit:start":
        await callback.message.edit_text(
            "✏️ Правка → 📅 Расписание\n\nЧьё расписание открыть?",
            reply_markup=await manual_edit_person_keyboard(),
        )
        await callback.answer()
        return

    if len(parts) >= 3 and parts[1] == "p":
        try:
            pid = int(parts[2])
        except ValueError:
            await callback.answer("Некорректный человек", show_alert=True); return
        person = await person_name_by_id(pid)
        if not person:
            await callback.answer("Не найдено", show_alert=True); return
        await callback.message.edit_text(
            f"✏️ Расписание · {person}\n\nВыберите день. Число справа — сколько записей в этот день.",
            reply_markup=await manual_edit_days_keyboard(pid, today),
        )
        await callback.answer(person)
        return

    if len(parts) >= 4 and parts[1] == "days":
        try:
            pid = int(parts[2])
            start = datetime.strptime(parts[3], "%Y%m%d").date()
        except Exception:
            await callback.answer("Некорректная дата", show_alert=True); return
        person = await person_name_by_id(pid)
        if not person:
            await callback.answer("Не найдено", show_alert=True); return
        await callback.message.edit_text(
            f"✏️ Расписание · {person}\n\nВыберите день:",
            reply_markup=await manual_edit_days_keyboard(pid, start),
        )
        await callback.answer()
        return

    if len(parts) >= 4 and parts[1] == "d":
        try:
            pid = int(parts[2])
            target = datetime.strptime(parts[3], "%Y%m%d").date()
        except Exception:
            await callback.answer("Некорректная дата", show_alert=True); return
        person = await person_name_by_id(pid)
        if not person:
            await callback.answer("Не найдено", show_alert=True); return
        items = await agenda_for_date(target, person)
        if not items:
            text = f"✏️ {person} · {target.strftime('%d.%m.%Y')}\n\nНа этот день записей нет."
        else:
            text = f"✏️ {person} · {target.strftime('%d.%m.%Y')}\n\nВыберите запись для ручной правки:"
        await callback.message.edit_text(text, reply_markup=await manual_edit_items_keyboard(pid, target))
        await callback.answer()
        return

    if len(parts) >= 6 and parts[1] == "i":
        try:
            pid = int(parts[2])
            target = datetime.strptime(parts[3], "%Y%m%d").date()
            typ = "event" if parts[4] == "e" else "template"
            target_id = int(parts[5])
            # Reject old template buttons without the original occurrence date.
            # They are ambiguous if an override moved the same template here.
            if typ == "template" and (len(parts) != 7 or len(parts[6]) != 8):
                raise ValueError("missing original date")
            original = datetime.strptime(parts[6], "%Y%m%d").date() if typ == "template" else target
        except Exception:
            await callback.answer("Кнопка устарела. Откройте расписание заново", show_alert=True); return
        person = await person_name_by_id(pid)
        # Fail closed if the button no longer identifies exactly one visible item.
        visible = await agenda_for_date(target, person) if person else []
        matches = [i for i in visible
                   if i.source_type == typ and i.source_id == target_id
                   and (typ == "event" or i.original_date == original.isoformat())]
        if len(matches) != 1:
            await callback.answer("Занятие изменилось. Откройте день заново", show_alert=True); return
        snapshot = await manual_target_snapshot(
            target_type=typ, target_id=target_id, target_date=original.isoformat(), person_id_value=pid
        )
        if not snapshot:
            await callback.answer("Запись уже изменилась или удалена", show_alert=True); return
        sid = await create_manual_edit_session(
            chat_id=callback.message.chat.id, user_id=uid, person_id=pid,
            target_type=typ, target_id=target_id, target_date=original.isoformat(),
        )
        is_period = (
            typ == "event"
            and (snapshot.get('category_key') in {'vacation','school_holiday'} or
                 (snapshot.get("end_date") and snapshot.get("end_date") != snapshot.get("event_date")))
        )
        await callback.message.edit_text(
            "✏️ Ручная правка записи\n\n" + _manual_snapshot_text(snapshot, target.strftime("%d.%m.%Y")) +
            "\n\nЧто изменить?",
            reply_markup=manual_edit_action_keyboard(sid, typ == "template", bool(is_period)),
        )
        await callback.answer()
        return

    if len(parts) >= 4 and parts[1] == "a":
        try:
            sid = int(parts[2])
        except ValueError:
            await callback.answer("Некорректная сессия", show_alert=True); return
        action = parts[3]
        session = await get_manual_edit_session(sid, chat_id=callback.message.chat.id, user_id=uid)
        if not session:
            await callback.answer("Сессия истекла", show_alert=True); return

        if action == "cancel":
            await set_manual_edit_status(sid, chat_id=callback.message.chat.id, user_id=uid, status="cancelled")
            await clear_conversation_draft(callback.message.chat.id, uid)
            await callback.message.edit_text("❌ Ручная правка отменена.")
            await callback.answer()
            return
        if action == "time":
            snapshot = await manual_target_snapshot(
                target_type=session["target_type"], target_id=int(session["target_id"]),
                target_date=str(session["target_date"]), person_id_value=int(session["person_id"]),
            )
            if not snapshot:
                await callback.answer("Запись уже изменилась или удалена", show_alert=True)
                return
            await clear_conversation_draft(callback.message.chat.id, uid)
            start = normalize_time_choice(snapshot.get("start_time"))
            end = normalize_time_choice(snapshot.get("end_time"))
            ok = await set_manual_time_picker_state(
                sid, chat_id=callback.message.chat.id, user_id=uid,
                start_time=start, end_time=end, reset=True,
            )
            if not ok:
                await callback.answer("Сессия истекла", show_alert=True)
                return
            await show_manual_time_picker(callback.message, sid, start, end)
            await callback.answer()
            return
        if action in {"title","location","period"}:
            prompts = {
                "title": "Введите новое название одним сообщением.",
                "location": "Введите новое место. «-» — убрать место.",
                "period": "Введите новый диапазон, например «с 12 по 25 октября».",
            }
            await set_manual_edit_status(
                sid, chat_id=callback.message.chat.id, user_id=uid,
                status="await_input", pending_field=action,
            )
            await set_conversation_draft(
                callback.message.chat.id, uid,
                {"kind":"manual_edit_input","session_id":sid,"field":action},
            )
            await callback.message.edit_text("✏️ " + prompts[action] + "\n\nДля отмены напишите «отмена».")
            await callback.answer()
            return
        if action == "category":
            await callback.message.edit_text(
                "🏷 Выберите новую категорию:",
                reply_markup=manual_edit_category_keyboard(sid),
            )
            await callback.answer()
            return
        if action == "delete":
            snapshot = await manual_target_snapshot(
                target_type=session["target_type"],
                target_id=int(session["target_id"]),
                target_date=str(session["target_date"]),
                person_id_value=int(session["person_id"]),
            )
            is_period = bool(
                snapshot
                and session["target_type"] == "event"
                and snapshot.get("end_date")
                and snapshot.get("end_date") != snapshot.get("event_date")
            )
            text_delete = (
                f"🗑 Удалить весь период {ru_date(snapshot.get('event_date'))} — {ru_date(snapshot.get('end_date'))}?"
                if is_period
                else "🗑 Удалить эту запись только на выбранный день?\n\nДля регулярного расписания остальные дни сохранятся."
            )
            await callback.message.edit_text(
                text_delete,
                reply_markup=manual_delete_confirm_keyboard(sid, series=False),
            )
            await callback.answer()
            return
        if action == "series":
            if session["target_type"] != "template":
                await callback.answer("Это не регулярная серия", show_alert=True); return
            await callback.message.edit_text(
                "🧹 Удалить всю регулярную серию?\n\nЭто затронет все будущие появления этого шаблона.",
                reply_markup=manual_delete_confirm_keyboard(sid, series=True),
            )
            await callback.answer()
            return

    if len(parts) >= 4 and parts[1] == "t":
        try:
            sid = int(parts[2])
        except (TypeError, ValueError):
            await callback.answer("Некорректная сессия", show_alert=True)
            return
        session = await get_manual_edit_session(sid, chat_id=callback.message.chat.id, user_id=uid)
        if not session or session["status"] != "time_picker" or session.get("pending_field") != "time":
            await callback.answer("Выбор времени истёк. Откройте «Правка» ещё раз.", show_alert=True)
            return
        current = session.get("pending") or {}
        start, end = current.get("start_time"), current.get("end_time")
        action = parts[3]
        if action == "back":
            await show_manual_time_picker(callback.message, sid, start, end)
        elif action == "hour" and len(parts) == 5 and parts[4] in {"s", "e"}:
            await callback.message.edit_text(
                f"🕐 Выберите ЧАС {'начала' if parts[4] == 's' else 'окончания'} (00–23)",
                reply_markup=manual_time_hours_keyboard(sid, parts[4]),
            )
        elif action == "minutes" and len(parts) == 7 and parts[4] in {"s", "e"}:
            try:
                hour, page = int(parts[5]), int(parts[6])
                if not 0 <= hour <= 23 or page not in {0, 1}:
                    raise ValueError
            except ValueError:
                await callback.answer("Некорректные часы", show_alert=True)
                return
            await callback.message.edit_text(
                f"🕐 {hour:02d}:__ — выберите МИНУТЫ {'начала' if parts[4] == 's' else 'окончания'}",
                reply_markup=manual_time_minutes_keyboard(sid, parts[4], hour, page),
            )
        elif action == "set" and len(parts) == 7 and parts[4] in {"s", "e"}:
            try:
                hour, minute = int(parts[5]), int(parts[6])
                if not 0 <= hour <= 23 or not 0 <= minute <= 59:
                    raise ValueError
            except ValueError:
                await callback.answer("Некорректное время", show_alert=True)
                return
            value = f"{hour:02d}:{minute:02d}"
            if parts[4] == "s":
                start = value
            else:
                end = value
            ok = await set_manual_time_picker_state(
                sid, chat_id=callback.message.chat.id, user_id=uid,
                start_time=start, end_time=end,
            )
            if not ok:
                await callback.answer("Сессия истекла", show_alert=True)
                return
            await show_manual_time_picker(callback.message, sid, start, end)
        elif action in {"noend", "clear"} and len(parts) == 4:
            if action == "clear":
                start = None
            end = None
            ok = await set_manual_time_picker_state(
                sid, chat_id=callback.message.chat.id, user_id=uid,
                start_time=start, end_time=end,
            )
            if not ok:
                await callback.answer("Сессия истекла", show_alert=True)
                return
            await show_manual_time_picker(callback.message, sid, start, end)
        elif action == "preview" and len(parts) == 4:
            error = validate_time_choice(start, end)
            if error:
                await callback.answer(error, show_alert=True)
                return
            ok = await set_manual_edit_pending(
                sid, chat_id=callback.message.chat.id, user_id=uid,
                field_name="time", changes={"start_time": start, "end_time": end},
            )
            if not ok:
                await callback.answer("Сессия истекла", show_alert=True)
                return
            await callback.message.edit_text(
                "✏️ Проверьте время перед сохранением:\n\n"
                + describe_time_choice(start, end) + "\n\nПрименить изменение?",
                reply_markup=manual_edit_confirm_keyboard(sid),
            )
        else:
            await callback.answer("Неизвестный выбор", show_alert=True)
            return
        await callback.answer()
        return

    if len(parts) >= 4 and parts[1] == "cat":
        try:
            sid = int(parts[2])
        except ValueError:
            await callback.answer("Некорректная сессия", show_alert=True); return
        key = parts[3]
        if key not in CATEGORY_UI:
            await callback.answer("Неизвестная категория", show_alert=True); return
        ok = await set_manual_edit_pending(
            sid, chat_id=callback.message.chat.id, user_id=uid,
            field_name="category",
            changes={"category_key": key, "category": CATEGORY_UI[key][1]},
        )
        if not ok:
            await callback.answer("Сессия истекла", show_alert=True); return
        await callback.message.edit_text(
            f"Новая категория: {CATEGORY_UI[key][0]} {CATEGORY_UI[key][1]}\n\nПрименить?",
            reply_markup=manual_edit_confirm_keyboard(sid),
        )
        await callback.answer()
        return

    if len(parts) >= 3 and parts[1] == "apply":
        try:
            sid = int(parts[2])
        except ValueError:
            await callback.answer("Некорректная сессия", show_alert=True); return
        session = await get_manual_edit_session(sid, chat_id=callback.message.chat.id, user_id=uid)
        if not session:
            await callback.answer("Сессия истекла", show_alert=True); return
        try:
            after = await apply_manual_edit_atomic(
                sid, chat_id=callback.message.chat.id, user_id=uid, action="update"
            )
        except Exception as exc:
            log.exception("Manual edit failed")
            await callback.answer(
                "Не удалось применить правку. Запись могла измениться; откройте её заново.",
                show_alert=True,
            )
            return
        await clear_conversation_draft(callback.message.chat.id, uid)
        person = session["person_name"]
        target = date.fromisoformat(session["target_date"])
        await callback.message.edit_text(
            "✅ Ручная правка применена.\n\n" +
            format_agenda(await agenda_for_date(target, person), target, title=f"{person} · {target.strftime('%d.%m.%Y')}"),
            reply_markup=await manual_edit_items_keyboard(int(session["person_id"]), target),
        )
        await callback.answer("Готово")
        return

    if len(parts) >= 4 and parts[1] == "del":
        try:
            sid = int(parts[2])
        except ValueError:
            await callback.answer("Некорректная сессия", show_alert=True); return
        mode = parts[3]
        session = await get_manual_edit_session(sid, chat_id=callback.message.chat.id, user_id=uid)
        if not session:
            await callback.answer("Сессия истекла", show_alert=True); return
        try:
            await apply_manual_edit_atomic(
                sid, chat_id=callback.message.chat.id, user_id=uid,
                action="delete_series" if mode == "series" else "delete_occurrence",
            )
        except Exception as exc:
            log.exception("Manual delete failed")
            await callback.answer(
                "Не удалось применить правку. Запись могла измениться; откройте её заново.",
                show_alert=True,
            )
            return
        await clear_conversation_draft(callback.message.chat.id, uid)
        person = session["person_name"]
        target = date.fromisoformat(session["target_date"])
        await callback.message.edit_text(
            "✅ Удалено.\n\n" +
            format_agenda(await agenda_for_date(target, person), target, title=f"{person} · {target.strftime('%d.%m.%Y')}"),
            reply_markup=await manual_edit_items_keyboard(int(session["person_id"]), target),
        )
        await callback.answer("Удалено")
        return

    await callback.answer("Неизвестное действие", show_alert=True)


@router.callback_query(F.data.startswith("vacation:"))
@router.callback_query(F.data.startswith("holiday:"))
async def holiday_menu_callback(callback: CallbackQuery) -> None:
    uid = callback.from_user.id
    if not authorized(uid) or not callback.message:
        return
    if callback.message.chat.type != "private" and not settings.allow_group_chats:
        return

    scope, action = (callback.data or "").split(":", 1)
    kind = 'vacation' if scope == 'vacation' else 'school_holiday'
    menu = vacation_menu_keyboard if kind == 'vacation' else holiday_menu_keyboard
    caption = '🏖️ Отпуска' if kind == 'vacation' else '🎒 Каникулы'
    # The menu is read-only except for launching a new wizard; refuse to
    # overwrite a meaningful active draft when the user switches workflows.
    if action in {'add', 'photo'}:
        if await protect_callback_draft_for_switch(callback, f'period_{action}:{kind}'):
            return
    if action == "add":
        await callback.message.answer(
            f"{caption} — выберите человека:",
            reply_markup=await period_person_keyboard(kind),
        )
        await callback.answer()
        return

    if action == "photo":
        await set_conversation_draft(
            callback.message.chat.id,
            uid,
            {"kind": "period_photo_wait", "period_kind": kind},
        )
        await callback.message.answer(
            f"📷 Пришлите фотографию или PDF с периодами: {caption.lower()}.\n\n"
            "После загрузки выберите человека. Я покажу найденные периоды "
            "перед записью. Ничего не сохраняется автоматически."
        )
        await callback.answer("Жду фото/PDF")
        return

    if action == "list":
        today = datetime.now(ZoneInfo(settings.family_timezone)).date()
        rows = await periods_after(today, kind)
        await callback.message.answer(
            _format_period_rows(rows, caption) + "\n\nЧто сделать?",
            reply_markup=menu(),
        )
        await callback.answer()
        return

    if action == "edit":
        today = datetime.now(ZoneInfo(settings.family_timezone)).date()
        rows = await periods_after(today, kind)
        if not rows:
            await callback.answer('Актуальных периодов для правки пока нет', show_alert=True)
            return
        await callback.message.edit_text(f'{caption} — выберите период для изменения:',
                                         reply_markup=period_edit_list_keyboard(rows, kind))
        await callback.answer()
        return

    if action == "close":
        # Viewing/closing the period menu must not silently delete other drafts.
        await callback.message.edit_text(f'{caption}: меню закрыто.')
        await callback.answer()
        return

    await callback.answer("Неизвестное действие", show_alert=True)


async def _open_period_editor(callback: CallbackQuery, event_id: int, kind: str,
                              *, new_message: bool = False) -> bool:
    """Open only a current, active, authorized period selected from its own list.

    This helper is shared by period:edit_item and draft:discard_and_switch;
    neither path writes calendar data before subsequent user confirmation.
    """
    uid = callback.from_user.id
    if (not authorized(uid) or not callback.message or
            (callback.message.chat.type != 'private' and not settings.allow_group_chats)):
        return False
    if kind not in {'vacation', 'school_holiday'} or event_id <= 0:
        await callback.answer('Некорректная кнопка периода', show_alert=True)
        return False
    # Family calendars use allowlisted shared access rather than person-level ACL.
    # Always revalidate both membership in the active people table and category.
    async with connection() as db:
        row = await (await db.execute(
            """SELECT e.id,e.person_id,e.event_date,e.end_date,e.category_key
               FROM events e JOIN people p ON p.id=e.person_id AND p.active=1
               WHERE e.id=? AND e.status='active' AND e.deleted_at IS NULL
                 AND e.category_key=?""", (event_id, kind),
        )).fetchone()
    today = datetime.now(ZoneInfo(settings.family_timezone)).date()
    if (not row or row['person_id'] is None or
            str(row['end_date'] or row['event_date']) < today.isoformat()):
        await callback.answer('Период изменился или больше недоступен', show_alert=True)
        return False
    pid = int(row['person_id'])
    snapshot = await manual_target_snapshot(
        target_type='event', target_id=event_id,
        target_date=str(row['event_date']), person_id_value=pid,
    )
    if not snapshot or snapshot.get('category_key') != kind:
        await callback.answer('Период уже изменился', show_alert=True)
        return False
    sid = await create_manual_edit_session(
        chat_id=callback.message.chat.id, user_id=uid, person_id=pid,
        target_type='event', target_id=event_id, target_date=str(row['event_date']),
    )
    text = ('✏️ Ручная правка периода\n\n' +
            _manual_snapshot_text(snapshot, str(row['event_date'])) + '\n\nЧто изменить?')
    if new_message:
        await callback.message.answer(text, reply_markup=manual_edit_action_keyboard(sid, False, True))
    else:
        await callback.message.edit_text(text, reply_markup=manual_edit_action_keyboard(sid, False, True))
    await callback.answer()
    return True


@router.callback_query(F.data.startswith("period:"))
async def period_callback(callback: CallbackQuery) -> None:
    uid = callback.from_user.id
    if not authorized(uid) or not callback.message:
        return
    if callback.message.chat.type != "private" and not settings.allow_group_chats:
        return

    data = callback.data or ""
    parts = data.split(":")

    if data == 'period:cancel:menu':
        # Closing a person-selection keyboard never clears a wizard/draft.
        await callback.message.edit_text('Выбор периода закрыт. Черновики не изменены.')
        await callback.answer()
        return
    if parts[:2] == ['period', 'cancel']:
        # Reject legacy and stale buttons, including buttons from older wizards.
        active = await get_conversation_draft(callback.message.chat.id, uid)
        if (len(parts) != 3 or not active or active.get('kind') != 'period_wizard'
                or not isinstance(active.get('_action_token'), str)
                or not secrets.compare_digest(parts[2], active['_action_token'])):
            await callback.answer('Кнопка периода устарела', show_alert=True)
            return
        cleared = await clear_conversation_draft_if_current(callback.message.chat.id, uid, active)
        if not cleared:
            await callback.answer('Кнопка устарела; новый черновик сохранён', show_alert=True)
            return
        await callback.message.edit_text('❌ Добавление периода отменено.')
        await callback.answer()
        return

    if parts[1:2] == ['edit_item']:
        if len(parts) != 4 or parts[2] not in {'vacation', 'school_holiday'}:
            await callback.answer('Кнопка периода устарела; откройте список заново', show_alert=True)
            return
        try:
            event_id = int(parts[3])
            if event_id <= 0:
                raise ValueError
        except ValueError:
            await callback.answer('Неверная кнопка периода', show_alert=True)
            return
        kind = parts[2]
        active = await get_conversation_draft(callback.message.chat.id, uid)
        if active and active.get('kind') in {'intent', 'group_schedule', 'batch', 'period_wizard', 'manual_edit_input', 'period_photo_wait', 'holiday_photo_wait'}:
            # Retain both the target category and event ID when crossing workflows.
            # The eventual editor revalidates them from SQLite, not from the callback.
            active['pending_switch_target'] = f'period_edit:{kind}:{event_id}'
            active['_action_token'] = secrets.token_hex(8)
            await set_conversation_draft(callback.message.chat.id, uid, active)
            await callback.message.answer(
                'Есть незавершённый черновик. Продолжить его или отменить и перейти к выбранному периоду?',
                reply_markup=draft_switch_keyboard(active['_action_token']),
            )
            await callback.answer()
            return
        await _open_period_editor(callback, event_id, kind)
        return

    if data == "period:school:both":
        if await protect_callback_draft_for_switch(callback, 'add'):
            return
        persons = [p["name"] for p in await get_people_records() if p["kind"] == "child"]
        if not persons:
            await callback.answer("Сначала добавьте детей в составе семьи", show_alert=True)
            return
        await _begin_period_wizard(
            callback.message, user_id=uid, period_kind="school_holiday", persons=persons
        )
        await callback.answer()
        return

    if len(parts) == 4 and parts[2] == "p":
        if await protect_callback_draft_for_switch(callback, 'add'):
            return
        mode = parts[1]
        try:
            pid = int(parts[3])
        except ValueError:
            await callback.answer("Некорректный человек", show_alert=True)
            return
        person = await person_name_by_id(pid)
        if not person:
            await callback.answer("Человек не найден", show_alert=True)
            return
        period_kind = "vacation" if mode == "vac" else "school_holiday"
        await _begin_period_wizard(
            callback.message, user_id=uid, period_kind=period_kind, persons=[person]
        )
        await callback.answer()
        return

    await callback.answer("Неизвестное действие", show_alert=True)


@router.callback_query(F.data.startswith("person:view:"))
async def person_view(callback: CallbackQuery) -> None:
    uid = callback.from_user.id
    if not authorized(uid) or not callback.message: return
    if callback.message.chat.type != "private" and not settings.allow_group_chats: return
    person = await person_name_by_id(int(callback.data.rsplit(":", 1)[-1]))
    if not person:
        await callback.answer("Не найдено", show_alert=True); return
    target = datetime.now(ZoneInfo(settings.family_timezone)).date()
    await set_conversation_state(callback.message.chat.id, uid, person=person, date_context=target.isoformat(), topic="agenda")
    await callback.message.answer(format_agenda(await agenda_for_date(target, person), target, title=f"👤 {person} — сегодня"))
    await callback.answer(person)


@router.callback_query(F.data.startswith("quickadd:"))
async def quick_add(callback: CallbackQuery) -> None:
    if not authorized(callback.from_user.id) or not callback.message: return
    kind = callback.data.split(":", 1)[1]
    if kind == 'clear':
        draft = await get_conversation_draft(callback.message.chat.id, callback.from_user.id)
        if not draft or draft.get('kind') == '_expired_draft':
            await callback.answer('Активного черновика нет', show_alert=True)
            return
        token = await _draft_action_token(callback.message.chat.id, callback.from_user.id, draft)
        await callback.message.answer(
            'Очистить этот черновик? Расписание в календаре не изменится.',
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text='🧹 Да, очистить черновик', callback_data=f'quickadd:clear:confirm:{token}'),
                InlineKeyboardButton(text='⬅️ Назад', callback_data=f'quickadd:clear:back:{token}'),
            ]]),
        )
        await callback.answer()
        return
    if kind.startswith('clear:confirm') or kind.startswith('clear:back'):
        parts = kind.split(':')
        active = await get_conversation_draft(callback.message.chat.id, callback.from_user.id)
        if (len(parts) != 3 or not active or active.get('kind') == '_expired_draft'
                or not isinstance(active.get('_action_token'), str)
                or not secrets.compare_digest(parts[2], active['_action_token'])):
            await callback.answer('Кнопка устарела; текущий черновик не изменён', show_alert=True)
            return
        if parts[1] == 'back':
            replacement = dict(active)
            replacement['_action_token'] = secrets.token_hex(8)
            if not await replace_conversation_draft_if_current(
                    callback.message.chat.id, callback.from_user.id, active, replacement):
                await callback.answer('Кнопка устарела; черновик не изменён', show_alert=True)
                return
            await callback.message.edit_text('Очистка отменена; черновик сохранён.')
            await callback.answer('Отменено')
            return
        if parts[1] != 'confirm':
            await callback.answer('Неверная кнопка', show_alert=True)
            return
        cleared = await clear_conversation_draft_if_current(
            callback.message.chat.id, callback.from_user.id, active,
        )
        if not cleared:
            await callback.answer('Кнопка устарела; новый черновик сохранён', show_alert=True)
            return
        if active.get('kind') == 'manual_edit_input':
            sid = int(active.get('session_id') or 0)
            if sid:
                await set_manual_edit_status(sid, chat_id=callback.message.chat.id,
                                             user_id=callback.from_user.id, status='cancelled')
        await callback.message.edit_text('Черновик очищен. Существующее расписание не изменено.')
        await callback.answer('Очищено')
        return
    # Old quickadd keyboard must not bypass an active workflow.
    if await protect_callback_draft_for_switch(callback, 'add'):
        return
    if kind == "vacation":
        await callback.message.answer(
            "🏖️ Чей отпуск?",
            reply_markup=await period_person_keyboard("vacation"),
        )
        await callback.answer()
        return
    if kind in {"school_holiday", "holiday"}:
        await callback.message.answer(
            "🎒 Для кого каникулы?",
            reply_markup=await period_person_keyboard("school_holiday"),
        )
        await callback.answer()
        return

    examples = {
        "chat": (
            "Просто напишите как человеку. Например:\n"
            "• «завтра BMX в 17»\n"
            "• «у выбранного человека завтра математика в 10»\n"
            "• «у Оли отпуск с 3 по 15 ноября»\n"
            "• «каждую среду английский в 18»\n"
            "• «каникулы у детей с 26 октября по 1 ноября»"
        ),
        "event": "Напишите: «У другого человека врач 12 октября в 16:00».",
        "recurring": "Напишите: «У выбранного человека BMX по средам и пятницам в 17:00 до конца месяца».",
        "change": "Для надёжной ручной правки нажмите «Правка» в главном меню. Также можно написать: «BMX выбранного человека завтра перенесли на 19:00».",
        "import": "Пришлите фото или PDF. Я сам распознаю людей, категории, даты и занятия; уточню только то, чего действительно не хватает.",
        "clear": "Напишите: «Удали всё расписание выбранного человека» или «Очисти школьное расписание другого человека».",
    }
    await callback.message.answer(examples.get(kind, "Просто опишите обычным текстом."))
    await callback.answer()


@router.callback_query(F.data.startswith("context:"))
async def context_callback(callback: CallbackQuery) -> None:
    uid = callback.from_user.id
    if not authorized(uid) or not callback.message:
        return
    if callback.message.chat.type != "private" and not settings.allow_group_chats:
        return

    data = callback.data or ""
    if data == "context:reset":
        await clear_conversation_state(callback.message.chat.id, uid)
        await callback.message.answer("♻️ Контекст сброшен.", reply_markup=MAIN_KB)
        await callback.answer("Сброшено")
        return

    if data == "context:school":
        state = await get_conversation_state(callback.message.chat.id, uid)
        ctx = _explicit_context(state)
        if not ctx.get("person"):
            await callback.answer("Сначала выберите человека", show_alert=True)
            return
        await set_explicit_context(
            callback.message.chat.id,
            uid,
            category="Школа",
            topic="import",
            source_mode="school_timetable",
        )
        state = await get_conversation_state(callback.message.chat.id, uid)
        await callback.message.answer(_context_summary(state), reply_markup=MAIN_KB)
        await callback.answer("Контекст файлов задан")
        return

    if data.startswith("context:person:"):
        try:
            pid = int(data.rsplit(":", 1)[-1])
        except ValueError:
            await callback.answer("Некорректный человек", show_alert=True)
            return
        person = await person_name_by_id(pid)
        if not person:
            await callback.answer("Человек не найден", show_alert=True)
            return
        await set_explicit_context(callback.message.chat.id, uid, person=person)
        state = await get_conversation_state(callback.message.chat.id, uid)
        await callback.message.answer(_context_summary(state), reply_markup=MAIN_KB)
        await callback.answer(person)
        return

    await callback.answer("Неизвестная команда", show_alert=True)


@router.callback_query(F.data.startswith("imp:"))
async def import_wizard_callback(callback: CallbackQuery) -> None:
    uid = callback.from_user.id
    if not authorized(uid) or not callback.message:
        return
    if callback.message.chat.type != "private" and not settings.allow_group_chats:
        return

    parts = (callback.data or "").split(":")
    if len(parts) < 3:
        await callback.answer("Некорректная кнопка", show_alert=True)
        return
    try:
        session_id = int(parts[1])
    except ValueError:
        await callback.answer("Некорректная сессия", show_alert=True)
        return

    session = await get_wizard_session(session_id, chat_id=callback.message.chat.id, user_id=uid)
    if not session:
        await callback.answer("Сессия импорта истекла. Пришлите файл ещё раз.", show_alert=True)
        return

    action = parts[2]
    if action == "cancel":
        await update_wizard_session(session_id, chat_id=session["chat_id"], user_id=uid, status="cancelled")
        try:
            Path(str(session.get("file_path") or "")).unlink(missing_ok=True)
        except Exception:
            pass
        await callback.message.edit_text("❌ Импорт отменён. Расписание не изменено.")
        await callback.answer()
        return

    if action == "hp" and len(parts) == 4:
        if session["status"] != "choose_person" or session.get("category_key") != "school_holiday":
            await callback.answer("Этот шаг уже выполнен или это не импорт каникул", show_alert=True)
            return

        target = parts[3]
        people_rows = await get_people_records()
        by_id = {int(p["id"]): p for p in people_rows}

        if target == "both":
            selected = [
                p for p in people_rows
                if p.get("kind") == "child"
            ]
            selected.sort(key=lambda p: p["name"].casefold())
        else:
            try:
                pid = int(target)
            except ValueError:
                await callback.answer("Некорректный получатель", show_alert=True)
                return
            p = by_id.get(pid)
            selected = [p] if p else []

        if not selected:
            await callback.answer("Получатель не найден", show_alert=True)
            return

        person_ids = [int(p["id"]) for p in selected]
        person_names = [str(p["name"]) for p in selected]
        await update_wizard_session(
            session_id,
            chat_id=session["chat_id"],
            user_id=uid,
            status="parsing",
            person_id=person_ids[0],
            category_key="school_holiday",
            payload_json=json.dumps(
                {"holiday_person_ids": person_ids, "holiday_persons": person_names},
                ensure_ascii=False,
            ),
        )
        session = await get_wizard_session(
            session_id,
            chat_id=callback.message.chat.id,
            user_id=uid,
        )
        await callback.message.edit_text(
            f"🎒 Каникулы: {' + '.join(person_names)}\\n\\n"
            "Анализирую фото/PDF и ищу только периоды каникул…\\n"
            "Ничего пока не записываю."
        )
        await callback.answer("Анализ")
        await _parse_import_wizard(callback, session)
        return

    if action == "gf" and len(parts) == 4:
        if session['status'] != 'choose_person':
            await callback.answer('Шаг устарел',show_alert=True);return
        await update_wizard_session(session_id,chat_id=session['chat_id'],user_id=uid,status='choose_category',payload_json=json.dumps({'family_recipient':True}))
        await callback.message.edit_text('Общее событие: выберите категорию',reply_markup=import_category_keyboard(session_id))
        await callback.answer();return

    if action == "p" and len(parts) == 4:
        if session["status"] != "choose_person":
            await callback.answer("Этот шаг уже выполнен", show_alert=True)
            return
        try:
            pid = int(parts[3])
        except ValueError:
            await callback.answer("Некорректный получатель", show_alert=True)
            return
        person = await person_name_by_id(pid)
        if not person:
            await callback.answer("Получатель не найден", show_alert=True)
            return
        await update_wizard_session(
            session_id, chat_id=session["chat_id"], user_id=uid,
            status="choose_category", person_id=pid,
        )
        await callback.message.edit_text(
            f"Получатель: 👤 {person}\n\nКакая это категория?",
            reply_markup=import_category_keyboard(session_id),
        )
        await callback.answer(person)
        return

    if action == "c" and len(parts) == 4:
        if session["status"] != "choose_category":
            await callback.answer("Этот шаг уже выполнен", show_alert=True)
            return
        key = parts[3]
        if key not in CATEGORY_UI:
            await callback.answer("Неизвестная категория", show_alert=True)
            return
        await update_wizard_session(
            session_id, chat_id=session["chat_id"], user_id=uid,
            status="parsing", category_key=key,
        )
        session = await get_wizard_session(session_id, chat_id=callback.message.chat.id, user_id=uid)
        await callback.message.edit_text(
            f"{category_label_with_icon(key)} · анализирую файл…\nНичего пока не записываю."
        )
        await callback.answer("Анализ")
        await _parse_import_wizard(callback, session)
        return

    if action == "m" and len(parts) == 4:
        if session["status"] != "choose_mode":
            await callback.answer("Этот шаг уже выполнен", show_alert=True)
            return
        mode = parts[3]
        if mode not in {"add", "replace"}:
            await callback.answer("Некорректный режим", show_alert=True)
            return
        raw = session.get("payload")
        if not raw:
            await callback.answer("Данные импорта потеряны", show_alert=True)
            return
        batch = BatchProposalPayload.model_validate(raw).model_copy(update={"import_mode": mode})
        if mode == "replace" and not scope_has_recurring(batch.model_dump(mode='json')):
            impact = await batch_replace_impact(batch)
            if impact.get("blocked"):
                await callback.answer(str(impact.get("summary") or "Нельзя безопасно заменить этот пакет"), show_alert=True)
                return
            batch = batch.model_copy(
                update={
                    "replacement_scope": impact,
                    "impact_summary": impact.get("summary"),
                }
            )
        proposal_id = await create_proposal(
            uid, int(session["inbox_id"]), str(session.get("instruction") or ""),
            batch.model_dump(mode="json"),
        )
        try:
            await send_batch_preview(callback.message, batch, proposal_id=proposal_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception('MANUAL_IMPORT_PREVIEW_FAILED')
            await callback.answer('Не удалось показать подтверждение. Можно повторить выбор режима.', show_alert=True)
            return
        await update_wizard_session(
            session_id, chat_id=session["chat_id"], user_id=uid,
            status="await_confirm", proposal_id=proposal_id,
            payload_json=json.dumps(batch.model_dump(mode="json"), ensure_ascii=False),
        )
        try:
            await callback.message.edit_text("✅ Режим импорта выбран. Полное подтверждение отправлено ниже.")
        except Exception:
            log.warning('IMPORT_MODE_EDIT_FAILED_PREVIEW_ALREADY_SENT')
        await callback.answer("Проверьте и подтвердите")
        return

    await callback.answer("Неизвестный шаг", show_alert=True)


def ai_edit_meaning_keyboard(sid: str, rev: int, nonce: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='Да, верно', callback_data=ai_edit.callback(sid,'yes',rev,nonce))],
        [InlineKeyboardButton(text='Нет / отменить', callback_data=ai_edit.callback(sid,'xm',rev,nonce))],
    ])


def ai_edit_final_keyboard(sid: str, rev: int, nonce: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='Утвердить изменения', callback_data=ai_edit.callback(sid,'ok',rev,nonce))],
        [InlineKeyboardButton(text='Вернуться / исправить', callback_data=ai_edit.callback(sid,'xf',rev,nonce))],
    ])


@router.callback_query(F.data.startswith('aied:'))
async def ai_edit_callback(callback: CallbackQuery) -> None:
    if not settings.ai_edit_v0811_enabled or not callback.message or not authorized(callback.from_user.id):
        await callback.answer('Недоступно', show_alert=True)
        return
    if callback.message.chat.type != 'private' and not settings.allow_group_chats:
        await callback.answer('Недоступно', show_alert=True)
        return
    try:
        _, action, sid, raw_revision, nonce = (callback.data or '').split(':')
        revision = int(raw_revision)
        if not re.fullmatch(r'[a-f0-9]{12}', sid) or not re.fullmatch(r'[a-f0-9]{12}', nonce):
            raise ValueError('BAD_CALLBACK_FORMAT')
        uid = callback.from_user.id
        chat_id = callback.message.chat.id
        if action in {'so','ss'}:
            scope = 'OCCURRENCE' if action == 'so' else 'SERIES'
            session,new_nonce = await ai_edit.select_scope(sid,chat_id,uid,revision,nonce,scope)
            await callback.message.edit_text(ai_edit.meaning_text(session['meaning']),
                                             reply_markup=ai_edit_meaning_keyboard(sid,session['revision'],new_nonce))
            await callback.answer('Выбрано')
        elif action == 'yes':
            body, preview, next_nonce = await ai_edit.meaning_confirm(sid,chat_id,uid,revision,nonce)
            await callback.message.edit_text(preview,reply_markup=ai_edit_final_keyboard(sid,revision+1,next_nonce))
            await callback.answer('Проверьте неделю')
        elif action == 'ok':
            result=await ai_edit.approve(sid,chat_id,uid,revision,nonce)
            d=date.fromisoformat(result['date']).strftime('%d.%m.%Y')
            # Only source of truth after commit is a fresh SQLite read.
            actual=await agenda_for_date(date.fromisoformat(result['date']),result['person'])
            verified=any(x.source_type==result['entity_type'] and x.source_id==result['entity_id']
                         and x.start_time==result['start'] and x.end_time==result['end'] for x in actual)
            if not verified:
                raise RuntimeError('POST_COMMIT_READ_MISMATCH')
            await callback.message.edit_text(f'✅ Сохранено: {result["person"]}, {d}, '
                                             f'{result["start"]}–{result["end"]}.')
            await callback.answer('Сохранено')
        elif action in {'xm','xf','xs'}:
            stage={'xm':'AWAIT_MEANING_CONFIRM','xf':'AWAIT_FINAL_APPROVAL','xs':'AWAIT_SCOPE'}[action]
            await ai_edit.cancel(sid,chat_id,uid,revision,nonce,stage)
            await callback.message.edit_text('❌ Отменено. Напишите исправленную фразу.')
            await callback.answer('Отменено')
        else:
            await callback.answer('Неизвестная кнопка',show_alert=True)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.warning('AI_EDIT_CALLBACK_REJECTED',exc_info=False)
        await callback.answer('Кнопка устарела, возник конфликт или данные изменились. '
                              'Ничего дополнительно не сохранено.',show_alert=True)


async def _seal_scope(proposal_id: int, uid: int, mode: str, *, start: str | None = None,
                      end: str | None = None, import_mode: str | None = None,
                      expected_sha256: str | None = None) -> tuple[dict, ProposalPayload | BatchProposalPayload, str]:
    """No live calendar changes: atomically bind a confirmed period to one proposal.

    A subsequent proposal:confirm is a separate action. Commit revalidates the
    sealed payload under BEGIN IMMEDIATE.
    """
    original = await get_proposal(proposal_id)
    if not original or original['status'] != 'pending':
        raise ValueError('Предложение истекло или уже обработано')
    if int(original['requester_user_id']) != uid:
        raise PermissionError('Срок может выбрать только автор запроса')
    created = datetime.fromisoformat(original['created_at']).replace(tzinfo=ZoneInfo('UTC'))
    if (datetime.now(ZoneInfo('UTC')) - created).total_seconds() > 3600:
        raise ValueError('Предложение старше 60 минут. Пришлите расписание снова')
    raw = original['payload']
    if raw.get('server_scope'):
        raise ValueError('Период уже выбран. Используйте новое подтверждение')
    fingerprint = scope_fingerprint(raw)
    if expected_sha256 is not None and fingerprint != expected_sha256:
        raise ValueError('Черновик изменился: создайте новый запрос')
    selected = scope_materialize(raw, mode, actor_id=uid, start=start, end=end)
    if import_mode == 'replace':
        if mode != 'WEEK':
            raise ValueError('Замена допускается только внутри выбранной недели')
        if selected.get('proposal_kind') != 'batch':
            raise ValueError('Для замены нужен пакет событий')
        selected['import_mode'] = 'replace'
    elif import_mode == 'add' and selected.get('proposal_kind') == 'batch':
        selected['import_mode'] = 'add'
    if selected.get('import_mode') == 'replace':
        if mode not in {'WEEK', 'ONCE'}:
            raise ValueError('Регулярную серию целиком заменять здесь запрещено')
        selected['replacement_scope'] = ({'week_scope': {'start': selected['server_scope']['start'],
                                                            'end': selected['server_scope']['end']}}
                                         if mode == 'WEEK' else {})
        batch = BatchProposalPayload.model_validate(selected)
        impact = await batch_replace_impact(batch)
        if impact.get('blocked'):
            raise ValueError('Замена отклонена: ' + str(impact.get('summary') or 'небезопасный период'))
        selected['replacement_scope'].update(impact)
        selected['impact_summary'] = impact.get('summary')
    # Recompute digest after the user has also selected add vs bounded replace.
    selected['server_scope']['payload_sha256'] = scope_fingerprint(selected)
    from .schedule_scope import validate_scope
    validate_scope(selected, uid)
    # For a weekly append, refuse any existing occurrences of the same category
    # on the same dates. This includes old unbounded recurring series.
    if mode == 'WEEK' and selected.get('import_mode', 'add') == 'add':
        for element in selected['items']:
            intent = element['intent']
            existing = await agenda_for_date(date.fromisoformat(element['resolved_date']), intent['person'])
            target = category_key_for_value(intent.get('category') or intent.get('title'))
            if any(category_key_for_value(entry.category_key or entry.category) == target for entry in existing):
                raise ValueError('На этой неделе уже есть занятия этой категории. Выберите «Заменить только неделю», чтобы избежать наложения')
    async with connection() as db:
        await db.execute('BEGIN IMMEDIATE')
        try:
            row = await (await db.execute('SELECT requester_user_id,status,payload_json FROM proposals WHERE id=?',
                                          (proposal_id,))).fetchone()
            if (not row or row['status'] != 'pending'
                    or int(row['requester_user_id']) != uid
                    or scope_fingerprint(json.loads(row['payload_json'])) != fingerprint
                    or json.loads(row['payload_json']).get('server_scope')):
                raise ValueError('Кнопка устарела или предложение изменилось')
            changed = await db.execute('UPDATE proposals SET payload_json=? WHERE id=? AND status=\'pending\'',
                                       (json.dumps(selected, ensure_ascii=False), proposal_id))
            if changed.rowcount != 1:
                raise ValueError('Предложение уже обработано')
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    shape = (BatchProposalPayload.model_validate(selected) if selected.get('proposal_kind') == 'batch'
             else ProposalPayload.model_validate(selected.get('payload', selected)))
    explanation = scope_text(selected)
    if selected.get('import_mode') == 'replace':
        explanation += '\n' + str(selected.get('impact_summary') or '')
    return selected, shape, explanation


def _scope_week_action_keyboard(proposal_id: int, start_day: date) -> InlineKeyboardMarkup:
    end_day = start_day + timedelta(days=6)
    digits = start_day.strftime('%Y%m%d')
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='➕ Добавить (без замены)', callback_data=f'scope:{proposal_id}:a{digits}')],
        [InlineKeyboardButton(text='🔄 Заменить только эту неделю', callback_data=f'scope:{proposal_id}:r{digits}')],
        [InlineKeyboardButton(text='❌ Отмена', callback_data=f'proposal:cancel:{proposal_id}')],
    ])


def _scope_week_start_keyboard(proposal_id: int, mode: str) -> InlineKeyboardMarkup:
    if mode == 'WEEK':
        suffixes = [('w0', 'Текущая неделя'), ('w1', 'Следующая неделя')]
    elif mode == 'UNTIL_DATE':
        suffixes = [('u0', 'Начать с текущей недели'), ('u1', 'Начать со следующей недели')]
    else:
        suffixes = [('f0', 'Начать с текущей недели'), ('f1', 'Начать со следующей недели')]
    other = {'WEEK': 'wx', 'UNTIL_DATE': 'ux', 'FOREVER': 'fx'}[mode]
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=name, callback_data=f'scope:{proposal_id}:{code}')]
        for code, name in suffixes
    ] + [[InlineKeyboardButton(text='📆 Указать другую неделю', callback_data=f'scope:{proposal_id}:{other}')],
         [InlineKeyboardButton(text='❌ Отмена', callback_data=f'proposal:cancel:{proposal_id}')]])


async def _scope_final_preview(message: Message, proposal_id: int, raw: dict,
                               shape: ProposalPayload | BatchProposalPayload, summary: str) -> None:
    if isinstance(shape, BatchProposalPayload):
        await send_batch_preview(message, shape, proposal_id=proposal_id,
                                 note='\n\n' + summary + '\n\nПодтвердите итоговый список и срок действия.',
                                 scope_confirmed=True)
    else:
        await message.answer(format_proposal(shape) + '\n\n' + summary,
                             reply_markup=final_confirm_keyboard(proposal_id))


@router.callback_query(F.data.startswith('scope:'))
async def schedule_scope_callback(callback: CallbackQuery) -> None:
    uid = callback.from_user.id
    if not authorized(uid) or not callback.message:
        return
    if callback.message.chat.type != 'private' and not settings.allow_group_chats:
        return
    try:
        _, pid_str, step = callback.data.split(':', 2)
        pid = int(pid_str)
        proposal = await get_proposal(pid)
        if not proposal or proposal['status'] != 'pending' or int(proposal['requester_user_id']) != uid:
            raise ValueError('Кнопка устарела или не принадлежит вам')
        if proposal['payload'].get('server_scope'):
            raise ValueError('Период уже выбран; используйте итоговое подтверждение')
        if not scope_is_creation(proposal['payload']):
            raise ValueError('В предложении нет новых событий')
        if step in {'week', 'until', 'forever'}:
            mode = {'week': 'WEEK', 'until': 'UNTIL_DATE', 'forever': 'FOREVER'}[step]
            if not scope_has_recurring(proposal['payload']):
                raise ValueError('Такой режим не поддерживается для разовой записи')
            if mode == 'FOREVER' and proposal['payload'].get('import_mode') == 'replace':
                raise ValueError('Нельзя бессрочно заменить расписание')
            await callback.message.answer('На какой неделе начать? Срок будет показан перед сохранением.',
                                          reply_markup=_scope_week_start_keyboard(pid, mode))
            await callback.answer()
            return
        if step == 'once':
            selected, shape, summary = await _seal_scope(pid, uid, 'ONCE')
        elif step in {'wx', 'ux', 'fx'}:
            mode = {'w': 'WEEK', 'u': 'UNTIL_DATE', 'f': 'FOREVER'}[step[0]]
            await set_conversation_draft(callback.message.chat.id, uid, {
                'kind': 'scope_start_date', 'proposal_id': pid, 'mode': mode,
                'fingerprint': scope_fingerprint(proposal['payload']),
            })
            await callback.message.answer(
                'Напишите любую дату нужной недели в формате ДД.ММ.ГГГГ. '
                'Я покажу границы недели Пн–Вс. Для отмены — «отмена».')
            await callback.answer()
            return
        elif re.fullmatch(r'w[01]', step):
            start_day = scope_monday(datetime.now(ZoneInfo(settings.family_timezone)).date(), int(step[1]))
            end_day = start_day + timedelta(days=6)
            await callback.message.answer(
                f'Выбрана неделя {start_day:%d.%m.%Y}–{end_day:%d.%m.%Y}.\n'
                'Добавить занятия или заменить уже существующее расписание ТОЛЬКО за эту неделю?',
                reply_markup=_scope_week_action_keyboard(pid, start_day))
            await callback.answer()
            return
        elif re.fullmatch(r'[ar]\d{8}', step):
            start_day = datetime.strptime(step[1:], '%Y%m%d').date()
            selected, shape, summary = await _seal_scope(
                pid, uid, 'WEEK', start=start_day.isoformat(),
                import_mode='replace' if step[0] == 'r' else 'add')
        elif re.fullmatch(r'u[01]', step):
            shift = int(step[1])
            start_day = scope_monday(datetime.now(ZoneInfo(settings.family_timezone)).date(), shift)
            await set_conversation_draft(callback.message.chat.id, uid, {
                'kind': 'scope_end_date', 'proposal_id': pid, 'start': start_day.isoformat(),
                'fingerprint': scope_fingerprint(proposal['payload']),
            })
            await callback.message.answer(
                f'Начало регулярного расписания: {start_day:%d.%m.%Y}.\n'
                'До какой даты включительно повторять? Введите ДД.ММ.ГГГГ (например, 31.05.2027). '
                'Для отмены — «отмена». До подтверждения изменений не будет.')
            await callback.answer()
            return
        elif re.fullmatch(r'f[01]', step):
            start_day = scope_monday(datetime.now(ZoneInfo(settings.family_timezone)).date(), int(step[1]))
            selected, shape, summary = await _seal_scope(pid, uid, 'FOREVER', start=start_day.isoformat())
        else:
            raise ValueError('Неизвестный шаг выбора периода')
        await _scope_final_preview(callback.message, pid, selected, shape, summary)
        await callback.answer('Проверьте итоговый список')
    except asyncio.CancelledError:
        raise
    except (ValueError, PermissionError, KeyError, TypeError) as exc:
        await callback.answer(str(exc)[:190], show_alert=True)


@router.callback_query(F.data.startswith("proposal:"))
async def proposal_callback(callback: CallbackQuery) -> None:
    uid = callback.from_user.id
    if not authorized(uid) or not callback.message: return
    if callback.message.chat.type != "private" and not settings.allow_group_chats: return
    try:
        _, action, raw_id = callback.data.split(":", 2); proposal_id = int(raw_id)
    except Exception:
        await callback.answer("Некорректная кнопка", show_alert=True); return
    # Includes legacy event creation, deletion and BMX/file-import commits.
    # Their existing single-confirm flow is not a two-consent transaction.
    if settings.ai_edit_v0811_enabled and action == "confirm":
        await callback.answer(
            "Старый способ сохранения выключен в экспериментальном AI-режиме. "
            "Ничего не записано; можно отменить черновик.",
            show_alert=True,
        )
        return
    proposal = await get_proposal(proposal_id)
    if not proposal or proposal["status"] != "pending":
        await callback.answer("Предложение уже обработано", show_alert=True); return
    user = await get_user(uid); role = user.get("role") if user else None
    if not proposal_action_allowed(
        uid, int(proposal["requester_user_id"]), role=role, settings=settings
    ):
        await callback.answer("Нет права подтверждать это изменение", show_alert=True); return

    raw = proposal["payload"]
    if raw.get("proposal_kind") == "batch":
        payload: ProposalPayload | BatchProposalPayload = BatchProposalPayload.model_validate(raw)
        status_value = payload.validation_status
    else:
        if raw.get("proposal_kind") == "single" and "payload" in raw: raw = raw["payload"]
        payload = ProposalPayload.model_validate(raw)
        status_value = payload.validation_status
    if status_value not in {"SAFE", "NEEDS_CONFIRMATION"}:
        await callback.answer(f"Нельзя применить: {status_value}", show_alert=True); return

    if action == "cancel":
        won = await cancel_proposal_atomic(proposal_id, uid)
        if not won:
            await callback.answer("Предложение уже обработано", show_alert=True); return
        wiz = await wizard_by_proposal(proposal_id, user_id=uid)
        await close_wizard_by_proposal(proposal_id, user_id=uid, status="cancelled")
        if wiz and wiz.get("file_path"):
            try:
                Path(str(wiz["file_path"])).unlink(missing_ok=True)
            except Exception:
                log.exception("Failed to remove cancelled import attachment")
        await callback.message.edit_text("❌ Изменение отменено."); await callback.answer(); return
    if action != "confirm":
        await callback.answer("Неизвестное действие", show_alert=True); return
    if scope_is_creation(proposal['payload']) and not proposal['payload'].get('server_scope'):
        await callback.answer('Сначала выберите срок действия. Ничего не сохранено.', show_alert=True)
        return
    try:
        _, apply_message, applied = await apply_proposal_atomic(proposal_id, uid)
    except Exception as exc:
        log.exception("Atomic apply failed")
        safe = (
            "Этот файл уже был успешно импортирован. Повторная запись заблокирована."
            if "уже был успешно импортирован" in str(exc)
            else ("Такая тренировка уже есть в календаре. Пакет не записан; исключите повторяющиеся занятия и создайте новое предложение."
                  if "Такая регулярная запись уже существует" in str(exc)
                  else "Данные изменились или операция больше не применима. Откройте действие заново.")
        )
        await callback.answer(safe, show_alert=True); return
    await close_wizard_by_proposal(proposal_id, user_id=uid, status="committed")
    wiz = await wizard_by_proposal(proposal_id, user_id=uid)
    if wiz and wiz.get("file_path"):
        try:
            Path(str(wiz["file_path"])).unlink(missing_ok=True)
        except Exception:
            pass
    if isinstance(applied, BatchProposalPayload):
        mode_text = "заменой" if applied.import_mode == "replace" else "добавлением"
        text = f"✅ Пакет обработан ({mode_text}). {apply_message}."
    else:
        text = "✅ Изменение сохранено.\n\n" + format_proposal(applied)
    await callback.message.edit_text(text)
    await callback.answer("Сохранено")
    if isinstance(applied, BatchProposalPayload) and applied.bmx_group_selection:
        selection = applied.bmx_group_selection
        pid = int(selection['person_id'])
        group = selection['group']
        if await get_person_bmx_group(pid) != group:
            await callback.message.answer(
                f'📌 Закрепить за {selection["person"]} группу «{group}» по умолчанию?\n'
                'Это отдельное действие и не требуется для текущего импорта.',
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text='Да, закрепить', callback_data=f'bmx:save_group:{proposal_id}')],
                    [InlineKeyboardButton(text='Нет, только на этот раз', callback_data=f'bmx:skip_group:{proposal_id}')],
                ]),
            )


@router.callback_query(F.data.startswith('draft:'))
async def draft_switch_callback(callback: CallbackQuery) -> None:
    uid = callback.from_user.id
    if not authorized(uid) or not callback.message:
        return
    if callback.message.chat.type != 'private' and not settings.allow_group_chats:
        return
    draft = await get_conversation_draft(callback.message.chat.id, uid)
    if not draft or draft.get('kind') == '_expired_draft':
        await callback.answer('Черновик устарел', show_alert=True)
        return
    parts = (callback.data or '').split(':')
    token = draft.get('_action_token')
    if (len(parts) != 3 or not isinstance(token, str)
            or not secrets.compare_digest(parts[2], token)):
        await callback.answer('Кнопка устарела. Откройте текущий черновик снова.', show_alert=True)
        return
    if parts[1] == 'resume':
        if not draft.get('pending_switch_target') and not draft.get('suspended_by_view'):
            await callback.answer('Этот переход уже завершён', show_alert=True)
            return
        replacement = dict(draft)
        replacement.pop('pending_switch_target', None)
        replacement.pop('suspended_by_view', None)
        replacement['_action_token'] = secrets.token_hex(8)
        if not await replace_conversation_draft_if_current(callback.message.chat.id, uid, draft, replacement):
            await callback.answer('Кнопка устарела; черновик изменился', show_alert=True)
            return
        draft = replacement
        if draft.get('kind') == 'group_schedule':
            msg = 'Продолжайте: укажите человека и группу («Тимур в средней группе»).'
        elif draft.get('kind') == 'manual_edit_input':
            msg = 'Продолжайте ручную правку: введите выбранное поле.'
        elif draft.get('kind') == 'period_wizard':
            msg = 'Продолжайте ввод периода.'
        elif draft.get('kind') == 'intent':
            msg = 'Продолжайте уточнение предыдущей команды или отмените черновик.'
        else:
            msg = 'Черновик восстановлен. Продолжайте заполнение.'
        await callback.message.edit_text(msg)
        await callback.answer('Черновик восстановлен')
        return
    if parts[1] == 'cancel':
        if not draft.get('suspended_by_view') or draft.get('pending_switch_target'):
            await callback.answer('Нет приостановленного черновика', show_alert=True)
            return
        if not await clear_conversation_draft_if_current(callback.message.chat.id, uid, draft):
            await callback.answer('Кнопка устарела; черновик изменился', show_alert=True)
            return
        if draft.get('kind') == 'manual_edit_input':
            sid = int(draft.get('session_id') or 0)
            if sid:
                await set_manual_edit_status(sid, chat_id=callback.message.chat.id,
                                             user_id=uid, status='cancelled')
        await callback.message.edit_text('Черновик отменён. Календарь не изменён.')
        await callback.answer('Отменено')
        return
    if parts[1] == 'discard_and_switch':
        target = draft.get('pending_switch_target')
        period_target = None
        if isinstance(target, str) and target.startswith('period_edit:'):
            tparts = target.split(':')
            if len(tparts) == 3 and tparts[1] in {'vacation', 'school_holiday'}:
                try:
                    eid = int(tparts[2])
                    if eid > 0:
                        period_target = (tparts[1], eid)
                except ValueError:
                    pass
        period_flow = None
        if isinstance(target, str) and target.startswith('period_'):
            flow_parts = target.split(':')
            if len(flow_parts) == 2 and flow_parts[0] in {'period_add', 'period_photo'} and flow_parts[1] in {'vacation', 'school_holiday'}:
                period_flow = (flow_parts[0], flow_parts[1])
        if target not in {'add','manual_edit'} and period_target is None and period_flow is None:
            await callback.answer('Нет ожидающего перехода', show_alert=True)
            return
        cleared = await clear_conversation_draft_if_current(callback.message.chat.id, uid, draft)
        if not cleared:
            await callback.answer('Черновик уже изменился; старая кнопка не действует', show_alert=True)
            return
        if draft.get('kind') == 'manual_edit_input':
            sid = int(draft.get('session_id') or 0)
            if sid:
                await set_manual_edit_status(sid, chat_id=callback.message.chat.id,
                                             user_id=uid, status='cancelled')
        if period_target is not None:
            # The callback action is acknowledged by _open_period_editor.
            await _open_period_editor(callback, period_target[1], period_target[0], new_message=True)
            return
        if period_flow is not None:
            flow, kind = period_flow
            if flow == 'period_photo':
                await set_conversation_draft(callback.message.chat.id, uid, {
                    'kind': 'period_photo_wait', 'period_kind': kind,
                    '_action_token': secrets.token_hex(8),
                })
                await callback.message.answer('📷 Пришлите фото или PDF с периодами. Перед записью покажу предпросмотр.')
            else:
                await callback.message.answer('Выберите человека:', reply_markup=await period_person_keyboard(kind))
        elif target == 'manual_edit':
            await callback.message.answer('✏️ Ручная правка', reply_markup=manual_edit_root_keyboard())
        else:
            await callback.message.answer('Добавление', reply_markup=add_keyboard())
        await callback.answer('Предыдущий черновик отменён')
        return
    await callback.answer('Некорректная кнопка', show_alert=True)


@router.callback_query(F.data.startswith('bmx:'))
async def bmx_membership_callback(callback: CallbackQuery) -> None:
    """Separate, identity-bound consent for persisting a BMX group."""
    uid = callback.from_user.id
    if not authorized(uid) or not callback.message:
        return
    if callback.message.chat.type != 'private' and not settings.allow_group_chats:
        return
    parts = (callback.data or '').split(':')
    if len(parts) != 3 or parts[1] not in {'save_group', 'skip_group'}:
        await callback.answer('Некорректная кнопка', show_alert=True)
        return
    try:
        proposal_id = int(parts[2])
        proposal = await get_proposal(proposal_id)
        selection = (proposal or {}).get('payload', {}).get('bmx_group_selection') or {}
        if (not proposal or proposal['status'] != 'applied' or
                int(proposal.get('confirmed_by') or 0) != uid or not selection):
            raise PermissionError('INVALID_BMX_MEMBERSHIP_CONSENT')
        if parts[1] == 'skip_group':
            await skip_person_bmx_group(actor_user_id=uid, proposal_id=proposal_id)
            await callback.message.edit_text('Группа не закреплена. Импорт расписания сохранён.')
            await callback.answer('Без закрепления')
            return
        user = await get_user(uid)
        role = user.get('role') if user else None
        if not proposal_action_allowed(uid, int(proposal['requester_user_id']), role=role, settings=settings):
            raise PermissionError('BMX_MEMBERSHIP_ACCESS_DENIED')
        pid = int(selection['person_id'])
        group = str(selection['group'])
        saved = await set_person_bmx_group(pid, group, actor_user_id=uid, proposal_id=proposal_id)
        await callback.message.edit_text('📌 Группа закреплена.' if saved else 'Группа уже закреплена.')
        await callback.answer('Сохранено' if saved else 'Уже сохранено')
    except (ValueError, KeyError, TypeError, PermissionError):
        await callback.answer('Не удалось подтвердить закрепление группы', show_alert=True)


@router.callback_query(F.data.startswith('rem:'))
async def reminder_callback(callback: CallbackQuery) -> None:
    if not callback.message or not authorized(callback.from_user.id):
        return
    if callback.message.chat.type != 'private' or callback.message.chat.id != callback.from_user.id:
        await callback.answer('Доступно только в личном чате', show_alert=True)
        return
    try:
        _, raw_id, action = (callback.data or '').split(':', 2)
        delivery = int(raw_id)
    except (ValueError, TypeError):
        await callback.answer('Некорректная кнопка', show_alert=True)
        return
    from .reminder_actions import act_on_reminder
    ok, result = await act_on_reminder(callback.from_user.id, delivery, action)
    if action == 'open' and ok:
        await callback.message.answer(result[:3500])
    elif ok:
        await callback.message.edit_reply_markup(reply_markup=None)
    await callback.answer(result[:180] if action != 'open' else 'Событие', show_alert=not ok)


@router.callback_query(F.data == "noop")
async def noop(callback: CallbackQuery) -> None:
    if authorized(callback.from_user.id): await callback.answer()


async def weather_notification_tick(bot: Bot, now: datetime) -> None:
    """Independent, bounded 06:00 weather send; never raises into digest logic.

    Claims are acquired before HTTP. Telegram delivery is at-least-once; a DB
    mark_sent failure after acceptance can yield a duplicate after retry.
    """
    if weather_retry_remaining(settings, now) > 0:
        return
    recipients = [uid for uid in await weather_pending_users(now.date()) if uid in settings.allowed_ids]
    if not recipients:
        return
    dedupe = f"weather:{now.date().isoformat()}"
    claimed: list[int] = []
    for uid in recipients:
        if await recipient_is_quiet(uid, now):
            continue
        if await claim_notification(uid, notification_type="weather", dedupe_key=dedupe,
                                    scheduled_for=now.date().isoformat()):
            claimed.append(uid)
    if not claimed:
        return
    try:
        family_agenda = await agenda_for_date(now.date())
        family_has_bmx = any(
            category_key_for_value(item.category_key or item.category or "") == "bmx" or
            re.search(r"(?i)(?<![a-zа-я])(?:bmx|бмх)(?![a-zа-я])", item.title or "")
            for item in family_agenda
        )
        report = await asyncio.wait_for(weather_text(settings, now, bmx_today=family_has_bmx), timeout=22)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.warning("WEATHER_MORNING_FETCH_UNAVAILABLE")
        for uid in claimed:
            try:
                await mark_notification_failed(uid, dedupe, "WEATHER_FETCH_FAILED")
            except Exception:
                log.exception("WEATHER_CLAIM_FAILURE_MARK_FAILED uid=%s", uid)
        return
    for uid in claimed:
        try:
            await bot.send_message(uid, report)
        except Exception:
            log.warning("WEATHER_MORNING_SEND_FAILED uid=%s", uid)
            try:
                await mark_notification_failed(uid, dedupe, "WEATHER_SEND_FAILED")
            except Exception:
                log.exception("WEATHER_SEND_FAILURE_MARK_FAILED uid=%s", uid)
            continue
        try:
            await mark_notification_sent(uid, dedupe)
        except Exception:
            # Telegram may have accepted it; never report this as a send failure.
            log.exception("WEATHER_SENT_BUT_DB_MARK_FAILED uid=%s", uid)


def reminder_actions_keyboard(delivery: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='⏰ +15 мин', callback_data=f'rem:{delivery}:s15'),
         InlineKeyboardButton(text='⏰ +30 мин', callback_data=f'rem:{delivery}:s30')],
        [InlineKeyboardButton(text='✅ Готово', callback_data=f'rem:{delivery}:done'),
         InlineKeyboardButton(text='📋 Открыть', callback_data=f'rem:{delivery}:open')],
    ])


async def notification_loop(bot: Bot) -> None:
    """Deterministic notifications: per-user digest, reminders and change alerts."""
    tz = ZoneInfo(settings.family_timezone)
    cleaned_on_date: str | None = None

    while True:
        try:
            from .runtime import maintenance_pending
            if maintenance_pending():
                await asyncio.sleep(2)
                continue
            now = datetime.now(tz)

            if cleaned_on_date != now.date().isoformat():
                expired_paths = await expire_wizards()
                for raw in expired_paths:
                    try:
                        Path(raw).unlink(missing_ok=True)
                    except Exception:
                        log.exception("Failed to remove expired wizard file")
                removed = await cleanup_old_attachments()
                if removed:
                    log.info("Removed %s expired attachments", removed)
                await cleanup_notification_deliveries()
                cleaned_on_date = now.date().isoformat()

            # Morning digest: each Telegram user has their own time/filter.
            for uid in await due_digest_users(now):
                if uid not in settings.allowed_ids:
                    continue
                dedupe = f"digest:{now.date().isoformat()}"
                claimed = await claim_notification(
                    uid,
                    notification_type="digest",
                    dedupe_key=dedupe,
                    scheduled_for=now.date().isoformat(),
                )
                if not claimed:
                    continue
                try:
                    # Automatic calendar delivery is deterministic, local and never
                    # waits on an AI provider (including timeout/backoff/retries).
                    deterministic_text = await build_user_digest(uid, now.date())
                    await bot.send_message(uid, deterministic_text)
                except Exception as exc:
                    log.exception("Digest send failed")
                    await mark_notification_failed(uid, dedupe, type(exc).__name__)
                    continue
                try:
                    await mark_notification_sent(uid, dedupe)
                except Exception:
                    # Telegram accepted delivery; do not model a SQLite error as
                    # a failed send. The existing bounded stale retry still applies.
                    log.exception("DIGEST_SENT_BUT_SQLITE_COMMIT_FAILED")

            # Upcoming event reminders. The dedupe key identifies one concrete
            # occurrence + configured reminder interval.
            for uid in await notification_users():
                if uid not in settings.allowed_ids:
                    continue
                for item, minutes, event_dt in await due_reminders_for_user(uid, now):
                    dedupe = (
                        f"reminder:{item.source_type}:{item.source_id}:"
                        f"{item.item_date}:{item.start_time}:{minutes}"
                    )
                    claimed = await claim_notification(
                        uid,
                        notification_type="reminder",
                        dedupe_key=dedupe,
                        scheduled_for=event_dt.isoformat(),
                        entity_type=item.source_type,
                        entity_id=item.source_id,
                    )
                    if not claimed:
                        continue
                    try:
                        content = reminder_text(item, minutes, now, event_dt)
                        delivery = await delivery_id(uid, dedupe, content)
                        await bot.send_message(uid, content,
                                               reply_markup=reminder_actions_keyboard(delivery) if delivery else None)
                        await mark_notification_sent(uid, dedupe)
                    except Exception as exc:
                        log.exception("Reminder send failed")
                        await mark_notification_failed(uid, dedupe, type(exc).__name__)

            # All-day period start/end alerts reuse notification_deliveries.
            for uid in await notification_users():
                if uid not in settings.allowed_ids or now.hour < 6 or await recipient_is_quiet(uid, now):
                    continue
                for period_row, kind in await due_period_notifications_for_user(uid, now):
                    dedupe = f"period_{kind}:{period_row.get('dedupe_token') or period_row['id']}"
                    if not await claim_notification(
                        uid,
                        notification_type=f"period_{kind}",
                        dedupe_key=dedupe,
                        scheduled_for=(
                            period_row["event_date"] if kind == "start"
                            else (period_row["end_date"] or period_row["event_date"])
                        ),
                        entity_type="event",
                        entity_id=int(period_row["id"]),
                    ):
                        continue
                    try:
                        await bot.send_message(uid, period_notification_text(period_row, kind, now))
                        await mark_notification_sent(uid, dedupe)
                    except Exception as exc:
                        log.exception("Period notification failed")
                        await mark_notification_failed(uid, dedupe, type(exc).__name__)

            # Immediate schedule-change alerts are driven by the deterministic
            # audit log, not by model interpretation.
            from .formatting import format_change_rows
            for uid in await notification_users():
                if uid not in settings.allowed_ids or await recipient_is_quiet(uid, now):
                    continue
                prefs = await get_notification_preferences(uid)
                if prefs.get('changes_mode') != 'immediate' or not int(prefs.get('enabled') or 0):
                    continue
                old_cursor = await read_change_cursor(uid)
                changes = await recent_audit_rows(720, after_id=old_cursor, limit=200)
                if not changes:
                    continue
                people_filter = await user_people_set(uid)
                category_filter = await user_category_map(uid)
                claimed_rows, claimed_keys = [], []
                safe_cursor = old_cursor
                for row in changes:
                    if len(claimed_rows) >= 20:
                        break
                    row_id = int(row['id'])
                    if not change_matches_preferences(row, people_filter, category_filter):
                        safe_cursor = row_id
                        continue
                    key = f'change:{row_id}'
                    claimed = await claim_notification(
                        uid, notification_type='change', dedupe_key=key,
                        entity_type=str(row.get('entity_type') or 'change'),
                        entity_id=row.get('entity_id'),
                    )
                    if claimed:
                        claimed_rows.append(row)
                        claimed_keys.append(key)
                        safe_cursor = row_id
                    elif await change_delivery_status(uid, key) == 'sent':
                        safe_cursor = row_id
                    elif await change_delivery_is_exhausted(uid, key):
                        log.warning('CHANGE_DELIVERY_RETRIES_EXHAUSTED')
                        safe_cursor = row_id
                    else:
                        # Pending stale retry: don't advance past an undelivered row.
                        break
                if not claimed_rows:
                    await advance_change_cursor(uid, safe_cursor)
                    continue
                try:
                    await bot.send_message(
                        uid, '🔄 Изменения расписания\n\n' + format_change_rows(claimed_rows),
                    )
                except Exception as exc:
                    log.exception('Change notification send failed')
                    for key in claimed_keys:
                        await mark_notification_failed(uid, key, type(exc).__name__)
                    continue
                try:
                    for key in claimed_keys:
                        await mark_notification_sent(uid, key)
                    await advance_change_cursor(uid, safe_cursor)
                except Exception:
                    # Telegram has accepted this batch: never call mark_failed.
                    # Cursor remains conservative; a crash here may duplicate.
                    log.exception('CHANGE_SENT_BUT_SQLITE_COMMIT_FAILED')

            # Opt-in evening briefing; shared filtering, no LLM dependency.
            for uid in await due_evening_users(now):
                if uid not in settings.allowed_ids:
                    continue
                tomorrow = now.date() + timedelta(days=1)
                dedupe = f'evening:{tomorrow.isoformat()}'
                if not await claim_notification(uid, notification_type='evening', dedupe_key=dedupe,
                                                scheduled_for=tomorrow.isoformat()):
                    continue
                try:
                    items = await filtered_agenda_for_user(uid, tomorrow, for_digest=True)
                    digest = format_evening_items(items, tomorrow)
                    if digest:
                        prefs = await get_notification_preferences(uid)
                        if int(prefs.get('weather_enabled') or 0):
                            try:
                                outlook = await asyncio.wait_for(
                                    weather_text(settings, now, mode='tomorrow',
                                                 bmx_today=any(category_key_for_value(i.category_key or i.category) == 'bmx' for i in items)),
                                    timeout=22,
                                )
                                digest += '\n\n' + outlook[:700]
                            except Exception:
                                log.info('EVENING_WEATHER_UNAVAILABLE')
                        await bot.send_message(uid, digest[:4000])
                    await mark_notification_sent(uid, dedupe)
                except Exception as exc:
                    log.exception('Evening briefing failed')
                    await mark_notification_failed(uid, dedupe, type(exc).__name__)

            # Durable one-shot snoozes. Original event and reminder status unchanged.
            for uid in await notification_users():
                if uid not in settings.allowed_ids or await recipient_is_quiet(uid, now):
                    continue
                for reminder in await due_snoozes(uid, now):
                    key = f"snooze:{reminder['id']}:{reminder['snooze_epoch']}"
                    if not await claim_notification(uid, notification_type='snooze', dedupe_key=key,
                                                    scheduled_for=reminder.get('scheduled_for')):
                        continue
                    msg = '⏰ Повторное напоминание\n\n' + str(reminder.get('message_text') or 'Запланированное событие')
                    try:
                        await bot.send_message(uid, msg[:3500], reply_markup=reminder_actions_keyboard(int(reminder['id'])))
                    except Exception as exc:
                        log.exception('Snooze Telegram send failed')
                        await mark_notification_failed(uid, key, type(exc).__name__)
                        continue
                    try:
                        await mark_notification_sent(uid, key)
                    except Exception:
                        # Telegram accepted it; never reclassify as a send failure.
                        log.exception('SNOOZE_SENT_BUT_SQLITE_COMMIT_FAILED')
                        continue
                    try:
                        await clear_delivered_snooze(uid, int(reminder['id']), int(reminder['snooze_epoch']))
                    except Exception:
                        # Key already sent, so duplicate delivery is suppressed.
                        log.exception('SNOOZE_SENT_BUT_CLEAR_PENDING_FAILED')

            # Weather is LAST: its independent failure must never suppress digests,
            # reminders, periods or change alerts. Scheduler remains single-owner.
            if weather_due(now, settings.weather_morning_time, settings.weather_auto_send):
                try:
                    await weather_notification_tick(bot, now)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("WEATHER_TICK_FAILED")

            await asyncio.sleep(30)

        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("notification loop error")
            await asyncio.sleep(30)


async def main() -> None:
    await init_db()
    await seed_allowed_users()
    await seed_default_people()
    await seed_categories()
    await backfill_category_keys()
    await ensure_notification_schema()
    await cleanup_old_attachments()
    provider_name = await get_runtime_provider_name()
    # The strict install/preflight checks live availability separately. Polling,
    # calendar menus and reminders must start even when optional AI is offline.
    pstatus = await provider_status(provider_name, live=False)
    log.info("AI provider=%s configured=%s model=%s (live check deferred)", provider_name, pstatus.configured, pstatus.model)
    if settings.telegram_proxy_url:
        log.info("Telegram proxy enabled")
        bot = Bot(settings.bot_token, session=AiohttpSession(proxy=settings.telegram_proxy_url))
    else:
        bot = Bot(settings.bot_token)
    from .runtime import heartbeat
    await bot.get_me(request_timeout=15)
    dp = Dispatcher()
    from .security import AllowlistMiddleware
    dp.message.outer_middleware(AllowlistMiddleware())
    dp.callback_query.outer_middleware(AllowlistMiddleware())
    from .family_ui import router as family_router
    dp.include_router(family_router)
    dp.include_router(notification_settings_router)
    dp.include_router(router)
    readiness_task = asyncio.create_task(heartbeat())
    log.info("DOMOVOY_READY")
    notification_task = asyncio.create_task(notification_loop(bot))
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        notification_task.cancel()
        readiness_task.cancel()
        await asyncio.gather(notification_task, readiness_task, return_exceptions=True)
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())

