"""Private read-only view of recurring schedule templates, not dated agenda items."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .agenda import agenda_for_date, _date_in_range, _parity_matches
from .categories import category_icon
from .config import get_settings
from .db import connection

WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
MODES = {"f": "♾ Бессрочные", "u": "📆 До даты"}
PAGE_SIZE = 8
PEOPLE_SIZE = 12


def today() -> date:
    return datetime.now(ZoneInfo(get_settings().family_timezone)).date()


def short(value, limit=120):
    value = " ".join(str(value or "").split())
    return value if len(value) <= limit else value[:limit-1] + "…"


def display_date(value):
    if not value:
        return "—"
    try:
        return date.fromisoformat(value).strftime("%d.%m.%Y")
    except (ValueError, TypeError):
        return "дата не распознана"


def button(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


def keyboard(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def list_callback(pid, mode, page):
    return f"regular:list:{pid}:{mode}:{page}"


def item_callback(pid, mode, page, tid):
    return f"regular:item:{pid}:{mode}:{page}:{tid}"


def nav(page, pages, make):
    rows = []
    if page > 0:
        rows.append(button("⬅️", make(page - 1)))
    if page + 1 < pages:
        rows.append(button("➡️", make(page + 1)))
    return [rows] if rows else []


def parse_action(action):
    if action == "open":
        return ("people", 0)
    if len(action) > 56:
        raise ValueError("callback too long")
    m = re.fullmatch(r"people:([0-9]{1,6})", action)
    if m:
        return ("people", int(m[1]))
    m = re.fullmatch(r"(list|item):([0-9]{1,19}):([fu]):([0-9]{1,6})(?::([0-9]{1,19}))?", action)
    if not m or (m[1] == "item") != bool(m[5]):
        raise ValueError("invalid action")
    pid, page, tid = int(m[2]), int(m[4]), int(m[5] or 0)
    if pid > 2**63-1 or tid > 2**63-1 or (m[1] == "item" and not tid):
        raise ValueError("invalid id")
    return (m[1], pid, m[3], page, tid)


def scope(pid, mode, moment):
    clauses = ["t.active=1", "p.active=1"]
    params = []
    if pid:
        clauses.append("t.person_id=?")
        params.append(pid)
    if mode == "f":
        clauses.append("NULLIF(t.valid_until, '') IS NULL")
    elif mode == "u":
        clauses.append("NULLIF(t.valid_until, '') >=?")
        params.append(moment.isoformat())
    else:
        raise ValueError("invalid mode")
    return " AND ".join(clauses), params


FROM = "FROM schedule_templates t JOIN people p ON p.id=t.person_id"
FIELDS = """t.id,t.person_id,p.name person,t.title,t.category,t.category_key,
t.weekday,t.week_parity,t.start_time,t.end_time,t.valid_from,t.valid_until,
t.suspend_on_school_holiday,t.sequence_no"""


async def people(page):
    async with connection() as db:
        await db.execute("PRAGMA query_only=ON")
        await db.execute("BEGIN")
        count = (await (await db.execute("SELECT COUNT(*) FROM people WHERE active=1")).fetchone())[0]
        pages = max(1, (count + PEOPLE_SIZE - 1)//PEOPLE_SIZE)
        page = min(page, pages - 1)
        records = await (await db.execute("SELECT id,name FROM people WHERE active=1 ORDER BY name,id LIMIT ? OFFSET ?", (PEOPLE_SIZE,page*PEOPLE_SIZE))).fetchall()
    rows = [[button("👨‍👩‍👧‍👦 Все участники", list_callback(0, "f", 0))]]
    rows.extend([[button(short(r["name"], 50), list_callback(r["id"], "f", 0))] for r in records])
    rows.extend(nav(page, pages, lambda n: f"regular:people:{n}"))
    return "♾ Постоянные занятия\nВыберите участника. Это базовое расписание, не календарь конкретной недели.", keyboard(rows)


async def select_rows(pid, mode, page, moment):
    where, params = scope(pid, mode, moment)
    async with connection() as db:
        await db.execute("PRAGMA query_only=ON")
        await db.execute("BEGIN")
        person = None
        if pid:
            person = await (await db.execute("SELECT name FROM people WHERE id=? AND active=1", (pid,))).fetchone()
            if not person:
                return None, [], 0, 0, 1
        count = (await (await db.execute(f"SELECT COUNT(*) {FROM} WHERE {where}", params)).fetchone())[0]
        pages = max(1, (count + PAGE_SIZE - 1)//PAGE_SIZE)
        page = min(page, pages-1)
        rows = await (await db.execute(
            f"""SELECT {FIELDS} {FROM} WHERE {where}
                ORDER BY t.weekday,t.start_time IS NULL,t.start_time,t.sequence_no IS NULL,t.sequence_no,p.name,t.id
                LIMIT ? OFFSET ?""", (*params,PAGE_SIZE,page*PAGE_SIZE))).fetchall()
    return person["name"] if person else "Все участники", [dict(r) for r in rows], count, page, pages


def time_label(row):
    start, end = short(row["start_time"], 12), short(row["end_time"], 12)
    return (f"{start}–{end}" if end else start) if start else "Без времени"


def parity_label(row):
    return {"even": "чётная неделя", "odd": "нечётная неделя", "all": "каждую неделю"}.get(row["week_parity"], "уточнить")


def short_line(row, all_people, moment):
    icon = category_icon(row["category_key"] or row["category"])
    person = f" · {short(row['person'], 60)}" if all_people else ""
    valid = (" · до " + display_date(row["valid_until"])) if row["valid_until"] else ""
    future = (" · с " + display_date(row["valid_from"])) if row["valid_from"] and row["valid_from"] > moment.isoformat() else ""
    parity = f" · {parity_label(row)}" if row["week_parity"] != "all" else ""
    return f"{icon} {WEEKDAYS[row['weekday']]} {time_label(row)} {short(row['title'])}{person}{parity}{valid}{future}"


async def listing(pid, mode, page, moment):
    person, records, count, page, pages = await select_rows(pid, mode, page, moment)
    if person is None:
        return "Этот участник больше не активен.", keyboard([[button("⬅️ Участники", "regular:open")]])
    lines = [f"{MODES[mode]} · {short(person,60)}", f"Серий: {count} · {page+1}/{pages}"]
    for i, row in enumerate(records, 1):
        lines.append(f"{i}. {short_line(row, pid == 0, moment)}")
    if not records:
        lines.append("Нет таких занятий.")
    lines.append("Разовые записи и переносы не включены. Нажмите номер для подробностей.")
    rows = [[button("✅ " + MODES[k] if mode == k else MODES[k], list_callback(pid,k,0)) for k in MODES]]
    choice = [button(str(i), item_callback(pid,mode,page,r["id"])) for i,r in enumerate(records,1)]
    rows.extend([choice[i:i+4] for i in range(0,len(choice),4)])
    rows.extend(nav(page, pages, lambda n: list_callback(pid,mode,n)))
    rows.append([button("⬅️ Участники", "regular:open"), button("🔄 Обновить", list_callback(pid,mode,page))])
    return "\n".join(lines), keyboard(rows)


async def get_item(pid, mode, tid, moment):
    where, params = scope(pid,mode,moment)
    async with connection() as db:
        await db.execute("PRAGMA query_only=ON")
        row = await (await db.execute(f"SELECT {FIELDS} {FROM} WHERE {where} AND t.id=?", (*params,tid))).fetchone()
    return dict(row) if row else None


async def occurrence(row, moment):
    """Offer the existing manual editor only for a verified visible occurrence."""
    try:
        start = max(moment,date.fromisoformat(row["valid_from"])) if row["valid_from"] else moment
        horizon = start + timedelta(days=27)
        end = min(horizon, date.fromisoformat(row["valid_until"])) if row["valid_until"] else horizon
    except (ValueError, TypeError, OverflowError):
        return None
    d = start + timedelta(days=(row["weekday"]-start.weekday())%7)
    candidates = set()
    async with connection() as db:
        await db.execute("PRAGMA query_only=ON")
        await db.execute("BEGIN")
        while d <= end:
            if _parity_matches(d,row["week_parity"]):
                override = await (await db.execute("SELECT action,new_date FROM overrides WHERE template_id=? AND original_date=?", (row["id"],d.isoformat()))).fetchone()
                if not override or override["action"] != "cancel":
                    try:
                        shown = date.fromisoformat(override["new_date"]) if override and override["new_date"] else d
                        if moment <= shown <= horizon:
                            candidates.add((shown,d))
                    except (ValueError, TypeError):
                        pass
            d += timedelta(days=7)
        # A valid past occurrence can have been moved into the current window.
        moved = await (await db.execute(
            """SELECT original_date,new_date FROM overrides
               WHERE template_id=? AND action='move' AND new_date>=? AND new_date<=?""",
            (row["id"],moment.isoformat(),horizon.isoformat()))).fetchall()
        for o in moved:
            try:
                origin, shown = date.fromisoformat(o["original_date"]),date.fromisoformat(o["new_date"])
                if (origin.weekday() == row["weekday"]
                        and _date_in_range(origin,row["valid_from"],row["valid_until"])
                        and _parity_matches(origin,row["week_parity"])):
                    candidates.add((shown,origin))
            except (ValueError,TypeError):
                continue
        for shown, origin in sorted(candidates):
            items = await agenda_for_date(shown,row["person"],db=db)
            matches = [it for it in items if it.source_type == "template" and it.source_id == row["id"] and it.original_date == origin.isoformat()]
            if len(matches) == 1:
                return shown, origin, matches[0]
    return None


async def detail(pid, mode, page, tid, moment):
    back = [button("⬅️ К списку", list_callback(pid,mode,page))]
    row = await get_item(pid,mode,tid,moment)
    if not row:
        return "Серия изменилась или недоступна. Откройте список заново.", keyboard([back])
    lines = [f"{short(row['title'],200)} · {short(row['person'],60)}",
             f"{WEEKDAYS[row['weekday']]} {time_label(row)} · {parity_label(row)}",
             f"Начало: {display_date(row['valid_from'])}",
             f"Окончание: {display_date(row['valid_until']) if row['valid_until'] else 'бессрочно'}",
             "Место в базовой серии не хранится; оно может быть задано для отдельной даты.",
             "Это шаблон. Разовые отмены, переносы и каникулы учитываются в календаре."]
    rows = []
    match = await occurrence(row,moment)
    if match:
        shown, origin, item = match
        lines.append(f"Доступное появление: {shown:%d.%m.%Y} · {short(item.start_time,12) or 'без времени'}")
        if item.location:
            lines.append("Место на эту дату: "+short(item.location,200))
        data = f"medit:i:{row['person_id']}:{shown:%Y%m%d}:t:{tid}:{origin:%Y%m%d}"
        if len(data.encode("utf-8")) <= 64:
            rows.append([button("✏️ Открыть дату для правки",data)])
            lines.append("Редактор позволяет изменить дату отдельно или закрыть серию; просмотр ничего не сохраняет.")
    else:
        lines.append("В ближайших четырёх неделях от начала просмотра нет доступного появления.")
    rows.append(back)
    return "\n".join(lines), keyboard(rows)


async def panel(action="open"):
    try:
        parsed = parse_action(action)
    except ValueError:
        return "Кнопка устарела. Откройте список заново.", keyboard([[button("⬅️ Участники","regular:open")]])
    if parsed[0] == "people":
        return await people(parsed[1])
    typ,pid,mode,page,tid = parsed
    moment = today()
    if typ == "list":
        return await listing(pid,mode,page,moment)
    return await detail(pid,mode,page,tid,moment)
