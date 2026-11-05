from __future__ import annotations

import re
import unicodedata
from typing import Any

import aiosqlite

from .db import connection

DEFAULT_CATEGORIES: dict[str, tuple[str, list[str]]] = {
    "school": ("Школа", ["школа", "урок", "уроки", "математика", "занимательная математика", "русский", "русский язык", "литература", "литературное чтение", "окружающий мир", "информатика", "физкультура", "физическая культура", "изо", "изобразительное искусство", "музыка", "труд", "технология", "основы религиозных культур", "орксэ"]),
    "homework": ("Домашнее задание", ["домашнее", "домашка", "дз", "задание"]),
    "english": ("Английский", ["английский", "english", "англ"]),
    "bmx": ("BMX", ["bmx", "бмх", "вмх", "велотренировка", "тренировка bmx"]),
    "sport": ("Спорт", ["спорт", "тренировка", "тренировки", "секция", "спортивная тренировка"]),
    "dance": ("Танцы", ["танцы", "танец", "хореография"]),
    "competition": ("Соревнования", ["соревнования", "старт", "гонка", "турнир"]),
    "medical": ("Врач", ["врач", "доктор", "поликлиника", "стоматолог", "анализы"]),
    "duty": ("Дежурство", ["дежурство", "дежурства", "дежурств", "дежурный", "дежурит", "дежурят", "дежурю", "дежурил", "дежурила"]),
    "trip": ("Поездка", ["поездка", "выезд", "экскурсия", "путешествие"]),
    "vacation": ("Отпуск", ["отпуск", "каникулы семьи"]),
    "school_holiday": ("Каникулы", ["каникулы", "школьные каникулы", "каникулы у детей"]),
    "family": ("Семья", ["семья", "семейное"]),
    "personal": ("Личное", ["личное", "личный"]),
    "extra_activity": ("Дополнительное занятие", ["дополнительное занятие", "кружок", "репетитор"]),
    "other": ("Другое", ["другое", "событие", "занятие"]),
}



CATEGORY_UI: dict[str, tuple[str, str]] = {
    "school": ("🏫", "Школа"),
    "homework": ("📖", "Домашнее задание"),
    "english": ("📚", "Английский"),
    "bmx": ("🚴", "BMX"),
    "sport": ("⚽", "Спорт"),
    "dance": ("💃", "Танцы"),
    "competition": ("🏆", "Соревнования"),
    "medical": ("🏥", "Врач"),
    "duty": ("🗓️", "Дежурство"),
    "trip": ("🚗", "Поездка"),
    "vacation": ("🏖️", "Отпуск"),
    "school_holiday": ("🎒", "Каникулы"),
    "family": ("👨‍👩‍👧‍👦", "Семья"),
    "personal": ("👤", "Личное"),
    "extra_activity": ("🧩", "Дополнительное занятие"),
    "other": ("📌", "Другое"),
}


def _category_fold(value: str) -> str:
    """NFKC + Unicode casefold, canonicalising Russian ё/e for category aliases."""
    return unicodedata.normalize('NFKC', str(value)).casefold().strip().replace('ё', 'е')


def category_key_for_value(value: str | None) -> str:
    if not value:
        return "other"
    folded = _category_fold(value)
    # New school-holiday semantics have priority for generic "каникулы".
    # Exact legacy alias "каникулы семьи" remains vacation for back-compat.
    if "каникулы семьи" not in folded and "каникул" in folded:
        return "school_holiday"
    for key, (display, aliases) in DEFAULT_CATEGORIES.items():
        if folded == _category_fold(key) or folded == _category_fold(display):
            return key
        if any(folded == _category_fold(a) for a in aliases):
            return key
    if "bmx" in folded or "бмх" in folded or folded == "вмх":
        return "bmx"
    if "школ" in folded or "урок" in folded:
        return "school"
    if "танц" in folded:
        return "dance"
    if re.search(r"\bдежур", folded):
        return "duty"
    if "англий" in folded:
        return "english"
    if "спорт" in folded or "трениров" in folded:
        return "sport"
    if re.search(r'(?<!\w)сем(?:ь\w*|ейн\w*)(?!\w)', folded):
        return "family"
    return "other"


EXTRA_ACTIVITY_KEYS = frozenset({'english', 'bmx', 'sport', 'dance', 'competition', 'extra_activity'})


def is_extra_activity(value: str | None) -> bool:
    """Explicit classification only: medical, trips and arbitrary events are not extracurricular."""
    return category_key_for_value(value) in EXTRA_ACTIVITY_KEYS


def activity_icon(value: str | None) -> str:
    icon = category_icon(value)
    return icon if icon == '🧩' else (f'🧩 {icon}' if is_extra_activity(value) else icon)


def category_icon(value: str | None) -> str:
    return CATEGORY_UI.get(category_key_for_value(value), ("📌", "Другое"))[0]


def category_label(value: str | None) -> str:
    key = category_key_for_value(value)
    return CATEGORY_UI.get(key, ("📌", str(value or "Другое")))[1]


def category_label_with_icon(value: str | None) -> str:
    return f"{activity_icon(value)} {category_label(value)}"


CATEGORY_MARKERS: dict[str, str] = {
    "school": "🔵",
    "homework": "🔵",
    "english": "🟡",
    "bmx": "🟠",
    "sport": "🟢",
    "dance": "🟣",
    "competition": "🔴",
    "medical": "🔴",
    "duty": "🟤",
    "trip": "⚪",
    "vacation": "⚪",
    "school_holiday": "🔵",
    "family": "⚪",
    "personal": "⚪",
    "extra_activity": "🟡",
    "other": "⚪",
}


def category_marker(value: str | None) -> str:
    return CATEGORY_MARKERS.get(category_key_for_value(value), "⚪")


def category_visual(value: str | None) -> str:
    key = category_key_for_value(value)
    icon, label = CATEGORY_UI.get(key, ("📌", "Другое"))
    return f"{category_marker(key)} {activity_icon(key)} {label}"


def is_school_category(value: str | None) -> bool:
    return category_key_for_value(value) in {"school", "homework"}

def _slugify(value: str) -> str:
    value = _category_fold(value)
    value = re.sub(r"\s+", "_", value)
    value = re.sub(r"[^a-zа-яё0-9_\-]+", "", value)
    return value[:48] or "other"


async def seed_categories() -> None:
    async with connection() as db:
        try:
            await db.execute('BEGIN IMMEDIATE')
            # Preflight all duty display/alias collisions before any seed writes.
            # Never claim a custom category with a system-key insertion.
            duty_display, duty_aliases = DEFAULT_CATEGORIES['duty']
            existing = await (await db.execute(
                'SELECT category_key,display_name FROM categories WHERE category_key=? OR display_name=? COLLATE NOCASE',
                ('duty', duty_display),
            )).fetchall()
            if any(r['category_key'] != 'duty' or r['display_name'] != duty_display for r in existing):
                raise ValueError('DUTY_CATEGORY_CONFLICT: custom category display already exists')
            for alias in {duty_display,'duty',*duty_aliases}:
                old = await (await db.execute('SELECT category_key FROM category_aliases WHERE alias=?',
                                                (_category_fold(alias),))).fetchone()
                if old and old['category_key'] != 'duty':
                    raise ValueError('DUTY_ALIAS_CONFLICT: '+_category_fold(alias))
            for key, (display, aliases) in DEFAULT_CATEGORIES.items():
                await db.execute(
                    "INSERT OR IGNORE INTO categories(category_key,display_name,is_system) VALUES(?,?,1)",
                    (key, display),
                )
                for alias in set([display, key, *aliases]):
                    await db.execute(
                        "INSERT OR IGNORE INTO category_aliases(alias,category_key) VALUES(?,?)",
                        (_category_fold(alias), key),
                    )
            await db.commit()
        except BaseException:
            await db.rollback()
            raise


async def _normalize_with_db(db: aiosqlite.Connection, raw: str | None, title: str | None, create_unknown: bool) -> tuple[str, str]:
    candidates = [x.strip() for x in [raw or "", title or ""] if x and x.strip()]
    for candidate in candidates:
        folded = _category_fold(candidate)
        row = await (
            await db.execute(
                """
                SELECT c.category_key,c.display_name
                FROM category_aliases a JOIN categories c ON c.category_key=a.category_key
                WHERE a.alias=?
                """,
                (folded,),
            )
        ).fetchone()
        if row:
            return str(row["category_key"]), str(row["display_name"])

    haystack = _category_fold(" ".join(candidates))
    if haystack:
        rows = await (
            await db.execute(
                """
                SELECT a.alias,c.category_key,c.display_name
                FROM category_aliases a JOIN categories c ON c.category_key=a.category_key
                ORDER BY length(a.alias) DESC
                """
            )
        ).fetchall()
        for row in rows:
            alias = _category_fold(str(row["alias"]))
            if len(alias) >= 3 and re.search(r'(?<!\w)' + re.escape(alias) + r'(?!\w)', haystack):
                return str(row["category_key"]), str(row["display_name"])

    if raw and create_unknown:
        key = "custom_" + _slugify(raw)
        display = raw.strip()[:80]
        await db.execute(
            "INSERT OR IGNORE INTO categories(category_key,display_name,is_system) VALUES(?,?,0)",
            (key, display),
        )
        await db.execute(
            "INSERT OR IGNORE INTO category_aliases(alias,category_key) VALUES(?,?)",
            (_category_fold(display), key),
        )
        return key, display
    return "other", "Другое"


async def normalize_category(raw: str | None, *, title: str | None = None, create_unknown: bool = False, db: aiosqlite.Connection | None = None) -> tuple[str, str]:
    if db is not None:
        return await _normalize_with_db(db, raw, title, create_unknown)
    async with connection() as own_db:
        result = await _normalize_with_db(own_db, raw, title, create_unknown)
        if create_unknown:
            await own_db.commit()
        return result


async def category_display(category_key_or_name: str | None) -> str:
    if not category_key_or_name:
        return "Другое"
    async with connection() as db:
        row = await (
            await db.execute(
                """SELECT c.display_name FROM categories c
                   LEFT JOIN category_aliases a ON a.category_key=c.category_key
                   WHERE c.category_key=? OR a.alias=?
                   ORDER BY c.is_system DESC LIMIT 1""",
                (category_key_or_name, _category_fold(category_key_or_name)),
            )
        ).fetchone()
    return str(row["display_name"]) if row else category_key_or_name


async def list_categories() -> list[dict[str, Any]]:
    async with connection() as db:
        rows = await (
            await db.execute("SELECT category_key,display_name,is_system FROM categories ORDER BY is_system DESC, display_name")
        ).fetchall()
    return [dict(r) for r in rows]
