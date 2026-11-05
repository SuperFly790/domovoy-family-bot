from __future__ import annotations

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .categories import CATEGORY_MARKERS, CATEGORY_UI, activity_icon
from .config import get_settings
from .access_policy import family_member_allowed, shared_feature_allowed, admin_feature_allowed
from .menu import MAIN_KB
from .reminder_actions import act_on_reminder
from .ai_providers import get_runtime_provider_name, provider_status, switch_runtime_provider, reset_runtime_provider
from .notifications import (
    get_notification_preferences,
    list_category_notification_preferences,
    list_person_notification_preferences,
    set_notification_pref,
    shift_digest_time,
    toggle_category_pref,
    toggle_person_notifications,
)

router = Router(name="notification_settings")
settings = get_settings()


def _authorized(uid: int | None) -> bool:
    return family_member_allowed(uid, settings)


def settings_root_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏠 Главное меню", callback_data="nset:menu")],
        [InlineKeyboardButton(text="🔔 Уведомления", callback_data="nset:open")],
        [InlineKeyboardButton(text="🤖 ИИ", callback_data="nset:ai")],
        [InlineKeyboardButton(text="❌ Закрыть", callback_data="nset:close")],
    ])


def _changes_label(value: str) -> str:
    return {
        "immediate": "сразу",
        "digest": "в утренней сводке",
        "off": "выкл",
    }.get(value, value)


async def notification_keyboard(uid: int) -> InlineKeyboardMarkup:
    p = await get_notification_preferences(uid)
    enabled = bool(p.get("enabled"))
    digest = bool(p.get("digest_enabled"))
    reminders = bool(p.get("reminders_enabled"))
    rows = [
        [InlineKeyboardButton(
            text=f"🔔 Все уведомления: {'ВКЛ' if enabled else 'ВЫКЛ'}",
            callback_data="nset:toggle:enabled",
        )],
        [InlineKeyboardButton(
            text=f"🌅 Утренняя сводка: {'ВКЛ' if digest else 'ВЫКЛ'} · {p.get('digest_time','07:00')}",
            callback_data="nset:toggle:digest_enabled",
        )],
        [
            InlineKeyboardButton(text="−30 мин", callback_data="nset:dtime:-30"),
            InlineKeyboardButton(text="+30 мин", callback_data="nset:dtime:30"),
        ],
        [InlineKeyboardButton(
            text=f"🌙 Обзор на завтра: {'ВКЛ' if p.get('evening_enabled') else 'ВЫКЛ'} · {p.get('evening_time','20:30')}",
            callback_data="nset:toggle:evening_enabled",
        )],
        [InlineKeyboardButton(
            text=f"⏰ Напоминания: {'ВКЛ' if reminders else 'ВЫКЛ'} · за {p.get('default_reminder_minutes',60)} мин",
            callback_data="nset:toggle:reminders_enabled",
        )],
        [
            InlineKeyboardButton(text="15 мин", callback_data="nset:rmin:15"),
            InlineKeyboardButton(text="30 мин", callback_data="nset:rmin:30"),
            InlineKeyboardButton(text="1 ч", callback_data="nset:rmin:60"),
            InlineKeyboardButton(text="2 ч", callback_data="nset:rmin:120"),
        ],
        [InlineKeyboardButton(
            text=f"🔄 Изменения: {_changes_label(str(p.get('changes_mode','digest')))}",
            callback_data="nset:changes",
        )],
        [
            InlineKeyboardButton(text="👥 Чьи события", callback_data="nset:people"),
            InlineKeyboardButton(text="📂 Категории", callback_data="nset:cats"),
        ],
        [InlineKeyboardButton(text="🔔 Проверить уведомления", callback_data="nset:test")],
        [InlineKeyboardButton(text="⬅️ Настройки", callback_data="nset:root")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def people_keyboard(uid: int) -> InlineKeyboardMarkup:
    rows = []
    for p in await list_person_notification_preferences(uid):
        mark = "✅" if int(p["enabled"]) else "❌"
        icon = "👨‍👩‍👧‍👦" if p["name"].casefold() == "семья" else "👤"
        rows.append([InlineKeyboardButton(
            text=f"{mark} {icon} {p['name']}",
            callback_data=f"nset:person:{p['id']}",
        )])
    rows.append([InlineKeyboardButton(text="⬅️ Уведомления", callback_data="nset:open")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def categories_keyboard(uid: int) -> InlineKeyboardMarkup:
    rows = []
    prefs = await list_category_notification_preferences(uid)
    visible = {"school","bmx","dance","sport","english","extra_activity","family","competition","medical","duty","vacation","school_holiday","other"}
    for c in prefs:
        key = str(c["category_key"])
        if key not in visible:
            continue
        icon, label = CATEGORY_UI.get(key, ("📌", c["display_name"]))
        marker = CATEGORY_MARKERS.get(key, "⚪")
        d = "✅" if int(c["digest_enabled"]) else "❌"
        r = "✅" if int(c["reminder_enabled"]) else "❌"
        rows.append([InlineKeyboardButton(
            text=f"{marker} {activity_icon(key)} {label} · сводка {d} · напом. {r}",
            callback_data=f"nset:cat:{key}",
        )])
    rows.append([InlineKeyboardButton(text="⬅️ Уведомления", callback_data="nset:open")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def category_detail_keyboard(uid: int, key: str) -> InlineKeyboardMarkup:
    prefs = {x["category_key"]: x for x in await list_category_notification_preferences(uid)}
    c = prefs.get(key) or {"digest_enabled":1,"reminder_enabled":1,"reminder_minutes":None}
    icon, label = CATEGORY_UI.get(key, ("📌", key))
    marker = CATEGORY_MARKERS.get(key, "⚪")
    d = "ВКЛ" if int(c["digest_enabled"]) else "ВЫКЛ"
    r = "ВКЛ" if int(c["reminder_enabled"]) else "ВЫКЛ"
    rows = [
        [InlineKeyboardButton(text=f"{marker} {activity_icon(key)} {label}", callback_data="noop")],
        [InlineKeyboardButton(text=f"🌅 В сводке: {d}", callback_data=f"nset:catdig:{key}")],
        [InlineKeyboardButton(text=f"⏰ Напоминание: {r}", callback_data=f"nset:catrem:{key}")],
        [InlineKeyboardButton(text="⬅️ Категории", callback_data="nset:cats")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def ai_settings_keyboard(uid: int) -> InlineKeyboardMarkup:
    active = await get_runtime_provider_name()
    rows = []
    if admin_feature_allowed(uid, settings):
        rows.extend([
            [InlineKeyboardButton(text=f"{'✅ ' if active == 'deepseek' else ''}☁️ DeepSeek API", callback_data="nset:aiprovider:deepseek")],
            [InlineKeyboardButton(text=f"{'✅ ' if active == 'gemini' else ''}✨ Google Gemini API", callback_data="nset:aiprovider:gemini")],
            [InlineKeyboardButton(text=f"{'✅ ' if active == 'ollama' else ''}🖥 Локальная Ollama", callback_data="nset:aiprovider:ollama")],
        ])
    rows.append([InlineKeyboardButton(text="🧪 Проверить провайдеров", callback_data="nset:aicheck")])
    if admin_feature_allowed(uid, settings):
        rows.append([InlineKeyboardButton(text="↩️ Использовать AI_PROVIDER из .env", callback_data="nset:aireset")])
    rows.append([InlineKeyboardButton(text="⬅️ Настройки", callback_data="nset:root")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def ai_status_text(uid: int, *, live: bool = False) -> str:
    active = await get_runtime_provider_name()
    ds = await provider_status("deepseek", live=live)
    gm = await provider_status("gemini", live=live)
    ol = await provider_status("ollama", live=live)
    def line(label: str, st) -> str:
        if not st.configured:
            mark = "⚪ не настроен"
        elif live:
            mark = "✅ доступен" if st.reachable else "❌ недоступен"
        else:
            mark = "🟡 настроен"
        return f"{label}: {mark} · {st.model}"
    rights = "переключение доступно только администратору"
    return (
        "🤖 ИИ\n\n"
        f"Текущий provider: { {'deepseek': '☁️ DeepSeek', 'gemini': '✨ Gemini', 'ollama': '🖥 Ollama', 'off': '⛔ Выключен'}.get(active, active)}\n\n"
        + line("☁️ DeepSeek", ds) + "\n"
        + line("✨ Gemini", gm) + "\n"
        + line("🖥 Ollama", ol) + "\n\n"
        + rights
    )


@router.message(F.text.casefold() == "настройки")
async def settings_entry(message: Message) -> None:
    if not message.from_user or not _authorized(message.from_user.id):
        return
    if message.chat.type != "private" and not settings.allow_group_chats:
        return
    await message.answer(
        "⚙️ Настройки\n\nУведомления и выбор AI-провайдера.",
        reply_markup=settings_root_keyboard(),
    )


@router.callback_query(F.data.startswith("nset:"))
async def settings_callback(callback: CallbackQuery) -> None:
    uid = callback.from_user.id
    if not _authorized(uid) or not callback.message:
        return
    if callback.message.chat.type != "private" and not settings.allow_group_chats:
        return

    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == "close":
        await callback.message.edit_text("Настройки закрыты.")
        await callback.answer()
        return

    if action == "menu":
        await callback.message.answer("🏠 Главное меню", reply_markup=MAIN_KB)
        await callback.answer()
        return

    if action == "root":
        await callback.message.edit_text(
            "⚙️ Настройки",
            reply_markup=settings_root_keyboard(),
        )
        await callback.answer()
        return

    if action == "open":
        await callback.message.edit_text(
            "🔔 Уведомления\n\nНастройки применяются только к вашему Telegram-пользователю.",
            reply_markup=await notification_keyboard(uid),
        )
        await callback.answer()
        return

    if action == "toggle" and len(parts) == 3:
        field = parts[2]
        prefs = await get_notification_preferences(uid)
        if field not in {"enabled","digest_enabled","reminders_enabled","evening_enabled"}:
            await callback.answer("Неизвестная настройка", show_alert=True)
            return
        await set_notification_pref(uid, field, 0 if int(prefs.get(field) or 0) else 1)
        await callback.message.edit_reply_markup(reply_markup=await notification_keyboard(uid))
        await callback.answer("Изменено")
        return

    if action == "dtime" and len(parts) == 3:
        value = await shift_digest_time(uid, int(parts[2]))
        await callback.message.edit_reply_markup(reply_markup=await notification_keyboard(uid))
        await callback.answer(f"Сводка: {value}")
        return

    if action == "rmin" and len(parts) == 3:
        await set_notification_pref(uid, "default_reminder_minutes", int(parts[2]))
        await callback.message.edit_reply_markup(reply_markup=await notification_keyboard(uid))
        await callback.answer("Интервал изменён")
        return

    if action == "changes":
        prefs = await get_notification_preferences(uid)
        current = str(prefs.get("changes_mode") or "digest")
        new = {"digest":"immediate","immediate":"off","off":"digest"}[current]
        await set_notification_pref(uid, "changes_mode", new)
        await callback.message.edit_reply_markup(reply_markup=await notification_keyboard(uid))
        await callback.answer(_changes_label(new))
        return

    if action == "people":
        await callback.message.edit_text(
            "👥 Чьи события присылать:",
            reply_markup=await people_keyboard(uid),
        )
        await callback.answer()
        return

    if action == "person" and len(parts) == 3:
        try:
            pid = int(parts[2])
        except ValueError:
            await callback.answer("Некорректный человек", show_alert=True)
            return
        await toggle_person_notifications(uid, pid)
        await callback.message.edit_reply_markup(reply_markup=await people_keyboard(uid))
        await callback.answer("Изменено")
        return

    if action == "cats":
        await callback.message.edit_text(
            "📂 Категории\n\nДля каждой категории отдельно выбирается участие в утренней сводке и напоминаниях.",
            reply_markup=await categories_keyboard(uid),
        )
        await callback.answer()
        return

    if action == "cat" and len(parts) == 3:
        key = parts[2]
        await callback.message.edit_text(
            "Настройка категории:",
            reply_markup=await category_detail_keyboard(uid, key),
        )
        await callback.answer()
        return

    if action == "catdig" and len(parts) == 3:
        key = parts[2]
        await toggle_category_pref(uid, key, "digest_enabled")
        await callback.message.edit_reply_markup(reply_markup=await category_detail_keyboard(uid, key))
        await callback.answer("Изменено")
        return

    if action == "catrem" and len(parts) == 3:
        key = parts[2]
        await toggle_category_pref(uid, key, "reminder_enabled")
        await callback.message.edit_reply_markup(reply_markup=await category_detail_keyboard(uid, key))
        await callback.answer("Изменено")
        return

    if action == "test":
        await callback.message.answer(
            "🔔 Тест уведомлений\n\nЕсли вы видите это сообщение, доставка Telegram работает."
        )
        await callback.answer("Тест отправлен")
        return

    if action == "ai":
        await callback.message.edit_text(
            await ai_status_text(uid, live=False),
            reply_markup=await ai_settings_keyboard(uid),
        )
        await callback.answer()
        return

    if action == "aicheck":
        await callback.message.edit_text(
            await ai_status_text(uid, live=True),
            reply_markup=await ai_settings_keyboard(uid),
        )
        await callback.answer("Проверка завершена")
        return

    if action == "aiprovider" and len(parts) == 3:
        if not admin_feature_allowed(uid, settings):
            await callback.answer("Нет доступа к изменению ИИ", show_alert=True)
            return
        target = parts[2]
        status = await switch_runtime_provider(target, actor_user_id=uid)
        if not status.configured or not status.reachable:
            await callback.answer(
                f"{target}: {status.detail}. Текущий provider не изменён.",
                show_alert=True,
            )
            return
        await callback.message.edit_text(
            await ai_status_text(uid, live=False),
            reply_markup=await ai_settings_keyboard(uid),
        )
        await callback.answer("ИИ переключён")
        return

    if action == "aireset":
        if not admin_feature_allowed(uid, settings):
            await callback.answer("Нет доступа к изменению ИИ", show_alert=True)
            return
        await reset_runtime_provider(actor_user_id=uid)
        await callback.message.edit_text(
            await ai_status_text(uid, live=False),
            reply_markup=await ai_settings_keyboard(uid),
        )
        await callback.answer("Используется AI_PROVIDER из .env")
        return

    await callback.answer("Неизвестная настройка", show_alert=True)
