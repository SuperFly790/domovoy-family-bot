from __future__ import annotations

from dataclasses import dataclass
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import get_settings
from .categories import category_key_for_value
from .db import connection


@dataclass
class AgendaItem:
    person: str
    category: str
    title: str
    item_date: str
    start_time: str | None
    end_time: str | None
    location: str | None
    sequence_no: int | None
    source_type: str
    source_id: int
    changed: bool = False
    category_key: str | None = None
    range_start: str | None = None
    range_end: str | None = None
    original_date: str | None = None  # original recurring date, not the moved display date


def _date_in_range(target: date, start: str | None, end: str | None) -> bool:
    if start and target < date.fromisoformat(start):
        return False
    if end and target > date.fromisoformat(end):
        return False
    return True


def _parity_matches(target: date, parity: str | None) -> bool:
    parity = parity or "all"
    if parity == "all":
        return True
    week = target.isocalendar().week
    return (parity == "even" and week % 2 == 0) or (parity == "odd" and week % 2 == 1)


async def _is_school_holiday(target: date, db=None) -> bool:
    # Legacy global holiday_periods are retained for old data/display only.
    # New school_holiday events are per-person and are the default source.
    if not get_settings().legacy_holiday_suppression:
        return False
    if db is not None:
        row = await (
            await db.execute(
                "SELECT 1 FROM holiday_periods WHERE scope IN ('school','all') AND start_date<=? AND end_date>=? LIMIT 1",
                (target.isoformat(), target.isoformat()),
            )
        ).fetchone()
        return bool(row)
    async with connection() as own_db:
        row = await (
            await own_db.execute(
                "SELECT 1 FROM holiday_periods WHERE scope IN ('school','all') AND start_date<=? AND end_date>=? LIMIT 1",
                (target.isoformat(), target.isoformat()),
            )
        ).fetchone()
    return bool(row)


async def _school_holiday_person_ids(target: date, db) -> set[int]:
    rows = await (
        await db.execute(
            """
            SELECT DISTINCT person_id
            FROM events
            WHERE category_key='school_holiday'
              AND status='active' AND deleted_at IS NULL
              AND event_date<=? AND COALESCE(end_date,event_date)>=?
            """,
            (target.isoformat(), target.isoformat()),
        )
    ).fetchall()
    return {int(r["person_id"]) for r in rows if r["person_id"] is not None}


@asynccontextmanager
async def _use_calendar_db(db=None):
    if db is None:
        async with connection() as own_db:
            yield own_db
    else:
        yield db


async def agenda_for_date(target: date, person_name: str | None = None, *, db=None) -> list[AgendaItem]:
    result: list[AgendaItem] = []

    async with _use_calendar_db(db) as db:
        legacy_holiday = await _is_school_holiday(target, db)
        holiday_people = await _school_holiday_person_ids(target, db)

        params: list[object] = [target.isoformat(), target.isoformat()]
        person_filter = " AND (p.active=1 OR e.person_id IS NULL)"
        if person_name:
            person_filter += " AND (p.name_key=? OR e.person_id IS NULL)"
            params.append(person_name.strip().casefold())

        rows = await (
            await db.execute(
                f"""
                SELECT e.id, e.person_id, COALESCE(p.name,'Семья') person, e.category, e.category_key, e.title, e.event_date, e.end_date,
                       e.start_time, e.end_time, e.location, e.sequence_no
                FROM events e LEFT JOIN people p ON p.id=e.person_id
                WHERE e.event_date<=? AND COALESCE(e.end_date,e.event_date)>=?
                  AND e.status='active' AND e.deleted_at IS NULL {person_filter}
                """,
                tuple(params),
            )
        ).fetchall()
        explicit_school_signatures: set[tuple[str, int | None, str | None, str]] = set()
        for r in rows:
            key = (r["category_key"] or "").casefold()
            is_school = key in {"school", "homework"} or "школ" in str(r["category"]).casefold()
            if is_school and (r["person_id"] in holiday_people or legacy_holiday):
                # School holidays are a calendar state, not destructive cancels:
                # hide exact school rows too while the bounded period is active.
                continue
            result.append(
                AgendaItem(
                    r["person"], r["category"], r["title"], target.isoformat(),
                    r["start_time"], r["end_time"], r["location"], r["sequence_no"], "event", int(r["id"]),
                    False, r["category_key"], r["event_date"], r["end_date"] or r["event_date"],
                )
            )
            if is_school:
                title_norm = " ".join(str(r["title"]).casefold().split())
                explicit_school_signatures.add(
                    (str(r["person"]).casefold(), r["sequence_no"], r["start_time"], title_norm)
                )

        t_params: list[object] = [target.weekday()]
        t_filter = " AND p.active=1"
        if person_name:
            t_filter = " AND p.name_key=?"
            t_params.append(person_name.strip().casefold())
        templates = await (
            await db.execute(
                f"""
                SELECT t.*, p.name person, p.id person_id
                FROM schedule_templates t JOIN people p ON p.id=t.person_id
                WHERE t.weekday=? AND t.active=1 {t_filter}
                """,
                tuple(t_params),
            )
        ).fetchall()

        for t in templates:
            t_key = (t["category_key"] or category_key_for_value(t["category"])).casefold()
            if t_key == "school" or "школ" in str(t["category"]).casefold():
                sig = (
                    str(t["person"]).casefold(),
                    t["sequence_no"],
                    t["start_time"],
                    " ".join(str(t["title"]).casefold().split()),
                )
                # Suppress only the exact matching recurring occurrence, not all school rows.
                if sig in explicit_school_signatures:
                    continue
            if not _date_in_range(target, t["valid_from"], t["valid_until"]):
                continue
            if not _parity_matches(target, t["week_parity"]):
                continue
            if (
                (int(t["person_id"]) in holiday_people and t_key in {"school", "homework"})
                or (legacy_holiday and int(t["suspend_on_school_holiday"]))
            ):
                continue
            override = await (
                await db.execute("SELECT * FROM overrides WHERE template_id=? AND original_date=?", (t["id"], target.isoformat()))
            ).fetchone()
            if override:
                if override["action"] == "cancel":
                    continue
                item_date = override["new_date"] or target.isoformat()
                if item_date != target.isoformat():
                    continue
                result.append(
                    AgendaItem(
                        t["person"], override["category_override"] or t["category"], override["title_override"] or t["title"], item_date,
                        ((override["new_start_time"] or None) if override["new_start_time"] is not None else t["start_time"]),
                        ((override["new_end_time"] or None) if override["new_end_time"] is not None else t["end_time"]),
                        override["location_override"], t["sequence_no"],
                        "template", int(t["id"]), True, t["category_key"], original_date=target.isoformat(),
                    )
                )
            else:
                result.append(
                    AgendaItem(
                        t["person"], t["category"], t["title"], target.isoformat(), t["start_time"], t["end_time"],
                        None, t["sequence_no"], "template", int(t["id"]), False, t["category_key"], original_date=target.isoformat(),
                    )
                )

        # A recurring occurrence moved FROM another date TO target.
        moved = await (
            await db.execute(
                """
                SELECT o.*, t.category, t.category_key, t.title, t.start_time AS tpl_start_time, t.end_time AS tpl_end_time,
                       t.sequence_no, t.valid_from, t.valid_until, t.week_parity,
                       t.suspend_on_school_holiday, t.active, p.name person, p.id person_id
                FROM overrides o
                JOIN schedule_templates t ON t.id=o.template_id
                JOIN people p ON p.id=t.person_id
                WHERE o.action='move' AND o.new_date=? AND t.active=1 AND p.active=1
                """,
                (target.isoformat(),),
            )
        ).fetchall()
        for o in moved:
            if person_name and o["person"].casefold() != person_name.casefold():
                continue
            if o["original_date"] == target.isoformat():
                continue
            original = date.fromisoformat(o["original_date"])
            if not _date_in_range(original, o["valid_from"], o["valid_until"]):
                continue
            if not _parity_matches(original, o["week_parity"]):
                continue
            o_key = (o["category_key"] or category_key_for_value(o["category"])).casefold()
            if (
                (int(o["person_id"]) in holiday_people and o_key in {"school", "homework"})
                or (legacy_holiday and int(o["suspend_on_school_holiday"]))
            ):
                continue
            result.append(
                AgendaItem(
                    o["person"], o["category_override"] or o["category"], o["title_override"] or o["title"], target.isoformat(),
                    ((o["new_start_time"] or None) if o["new_start_time"] is not None else o["tpl_start_time"]),
                    ((o["new_end_time"] or None) if o["new_end_time"] is not None else o["tpl_end_time"]),
                    o["location_override"], o["sequence_no"], "template", int(o["template_id"]), True, o["category_key"], original_date=o["original_date"],
                )
            )

    result.sort(key=lambda x: (x.person, x.start_time is None and x.sequence_no is None, x.start_time or "99:99", x.sequence_no or 99, x.title))
    return result


async def agenda_for_range(start: date, end: date, person_name: str | None = None, *, db=None) -> dict[str, list[AgendaItem]]:
    result: dict[str, list[AgendaItem]] = {}
    current = start
    while current <= end:
        result[current.isoformat()] = await agenda_for_date(current, person_name, db=db)
        current += timedelta(days=1)
    return result


async def next_activity(person_name: str | None, category: str | None, days: int = 60) -> AgendaItem | None:
    now = datetime.now(ZoneInfo(get_settings().family_timezone))
    today = now.date()
    query = category.casefold() if category else None
    for offset in range(days + 1):
        items = await agenda_for_date(today + timedelta(days=offset), person_name)
        # agenda_for_date is grouped by person, not chronological across people.
        # Untimed entries still belong to their calendar day and follow timed ones.
        items.sort(key=lambda i: (i.start_time is None, i.start_time or "", i.sequence_no or 99))
        for item in items:
            if offset == 0 and item.start_time:
                if datetime.fromisoformat(f"{item.item_date}T{item.start_time}").replace(tzinfo=now.tzinfo) <= now:
                    continue
            if not query or query in item.category.casefold() or query in item.title.casefold():
                return item
    return None


async def recent_changes(hours: int = 24) -> list[dict]:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    async with connection() as db:
        rows = await (
            await db.execute(
                """
                SELECT action, entity_type, entity_id, before_json, after_json, source_proposal_id, created_at
                FROM audit_log
                WHERE created_at>=?
                ORDER BY created_at DESC
                LIMIT 50
                """,
                (cutoff,),
            )
        ).fetchall()
    return [dict(r) for r in rows]


async def holidays_after(target: date, limit: int = 5) -> list[dict]:
    async with connection() as db:
        rows = await (
            await db.execute(
                "SELECT id,name,start_date,end_date,scope FROM holiday_periods WHERE end_date>=? ORDER BY start_date LIMIT ?",
                (target.isoformat(), limit),
            )
        ).fetchall()
    return [dict(r) for r in rows]



async def periods_after(
    target: date,
    category_key: str,
    *,
    person_name: str | None = None,
    limit: int = 30,
) -> list[dict]:
    params: list[object] = [category_key, target.isoformat()]
    person_sql = ""
    if person_name:
        person_sql = " AND p.name_key=?"
        params.append(person_name.strip().casefold())
    params.append(limit)
    async with connection() as db:
        rows = await (
            await db.execute(
                f"""
                SELECT e.id,e.person_id,COALESCE(p.name,'Семья') person,e.category,e.category_key,e.title,
                       e.event_date,e.end_date,e.source
                FROM events e LEFT JOIN people p ON p.id=e.person_id
                WHERE e.category_key=? AND e.status='active' AND e.deleted_at IS NULL
                  AND COALESCE(e.end_date,e.event_date)>=?
                  {person_sql}
                ORDER BY e.event_date,e.end_date,p.name
                LIMIT ?
                """,
                tuple(params),
            )
        ).fetchall()
    return [dict(r) for r in rows]
