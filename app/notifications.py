from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .agenda import AgendaItem, agenda_for_date
from .categories import (
    CATEGORY_MARKERS,
    CATEGORY_UI,
    category_key_for_value,
    category_marker,
    activity_icon,
)
from .config import get_settings
from .notification_rules import in_quiet_hours, due_in_window
from .db import connection, get_people_records
import logging

_notification_log = logging.getLogger(__name__)


def _recipient_quiet(now: datetime, preferences: dict[str, Any]) -> bool:
    """Fail closed per recipient on invalid persisted hours; don't abort others."""
    try:
        return in_quiet_hours(now, str(preferences.get('quiet_start') or '22:00'),
                              str(preferences.get('quiet_end') or '06:00'))
    except (ValueError, TypeError, AttributeError):
        _notification_log.error('INVALID_QUIET_HOURS_FOR_USER_NOTIFICATION_SUPPRESSED')
        return True


NOTIFICATION_SCHEMA = r"""
CREATE TABLE IF NOT EXISTS notification_preferences (
  user_id INTEGER PRIMARY KEY,
  enabled INTEGER NOT NULL DEFAULT 1,
  digest_enabled INTEGER NOT NULL DEFAULT 1,
  weather_enabled INTEGER NOT NULL DEFAULT 0,
  digest_time TEXT NOT NULL DEFAULT '07:00',
  reminders_enabled INTEGER NOT NULL DEFAULT 1,
  default_reminder_minutes INTEGER NOT NULL DEFAULT 60,
  evening_enabled INTEGER NOT NULL DEFAULT 0,
  evening_time TEXT NOT NULL DEFAULT '20:30',
  quiet_start TEXT NOT NULL DEFAULT '22:00',
  quiet_end TEXT NOT NULL DEFAULT '06:00',
  changes_mode TEXT NOT NULL DEFAULT 'digest'
    CHECK(changes_mode IN ('immediate','digest','off')),
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS notification_person_preferences (
  user_id INTEGER NOT NULL,
  person_id INTEGER NOT NULL REFERENCES people(id),
  enabled INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY(user_id, person_id)
);

CREATE TABLE IF NOT EXISTS notification_category_preferences (
  user_id INTEGER NOT NULL,
  category_key TEXT NOT NULL REFERENCES categories(category_key),
  digest_enabled INTEGER NOT NULL DEFAULT 1,
  reminder_enabled INTEGER NOT NULL DEFAULT 1,
  reminder_minutes INTEGER,
  PRIMARY KEY(user_id, category_key)
);

CREATE TABLE IF NOT EXISTS notification_deliveries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  notification_type TEXT NOT NULL,
  dedupe_key TEXT NOT NULL,
  scheduled_for TEXT,
  entity_type TEXT,
  entity_id INTEGER,
  status TEXT NOT NULL DEFAULT 'claimed'
    CHECK(status IN ('claimed','sent','failed')),
  attempted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  sent_at TEXT,
  last_error TEXT,
  attempt_count INTEGER NOT NULL DEFAULT 0,
  snooze_epoch INTEGER,
  acknowledged INTEGER NOT NULL DEFAULT 0,
  message_text TEXT,
  UNIQUE(user_id, dedupe_key)
);

CREATE INDEX IF NOT EXISTS idx_notification_delivery_status
ON notification_deliveries(status, attempted_at);

-- Independent cursor per recipient prevents O(users * audit-window) rescans.
-- Extra table is additive and older releases ignore it on rollback.
CREATE TABLE IF NOT EXISTS notification_change_cursors (
  user_id INTEGER PRIMARY KEY,
  last_audit_id INTEGER NOT NULL DEFAULT 0
);
"""


async def ensure_notification_schema() -> None:
    settings = get_settings()
    async with connection() as db:
        await db.executescript(NOTIFICATION_SCHEMA)
        cols = {str(r["name"]) for r in await (await db.execute("PRAGMA table_info(notification_deliveries)")).fetchall()}
        if "attempt_count" not in cols:
            await db.execute("ALTER TABLE notification_deliveries ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0")
        pref_cols = {str(r["name"]) for r in await (await db.execute("PRAGMA table_info(notification_preferences)")).fetchall()}
        for name, expression in {
            'evening_enabled': 'INTEGER NOT NULL DEFAULT 0',
            'evening_time': "TEXT NOT NULL DEFAULT '20:30'",
            'quiet_start': "TEXT NOT NULL DEFAULT '22:00'",
            'quiet_end': "TEXT NOT NULL DEFAULT '06:00'",
        }.items():
            if name not in pref_cols:
                await db.execute(f'ALTER TABLE notification_preferences ADD COLUMN {name} {expression}')
        delivery_cols = {str(r['name']) for r in await (await db.execute('PRAGMA table_info(notification_deliveries)')).fetchall()}
        for name, expression in {
            'snooze_epoch': 'INTEGER',
            'acknowledged': 'INTEGER NOT NULL DEFAULT 0',
            'message_text': 'TEXT',
        }.items():
            if name not in delivery_cols:
                await db.execute(f'ALTER TABLE notification_deliveries ADD COLUMN {name} {expression}')
        if "weather_enabled" not in pref_cols:
            await db.execute("ALTER TABLE notification_preferences ADD COLUMN weather_enabled INTEGER NOT NULL DEFAULT 0")
        for uid in settings.allowed_ids:
            await db.execute(
                """
                INSERT INTO notification_preferences(user_id,digest_time)
                VALUES(?,?)
                ON CONFLICT(user_id) DO NOTHING
                """,
                (uid, settings.morning_digest_time),
            )
        people = await (await db.execute("SELECT id FROM people WHERE active=1")).fetchall()
        categories = await (await db.execute("SELECT category_key FROM categories")).fetchall()
        for uid in settings.allowed_ids:
            for p in people:
                await db.execute(
                    """
                    INSERT OR IGNORE INTO notification_person_preferences(user_id,person_id,enabled)
                    VALUES(?,?,1)
                    """,
                    (uid, p["id"]),
                )
            for c in categories:
                key = str(c["category_key"])
                reminder_default = 0 if key in {"school", "homework"} else 1
                await db.execute(
                    """
                    INSERT OR IGNORE INTO notification_category_preferences(
                      user_id,category_key,digest_enabled,reminder_enabled,reminder_minutes
                    ) VALUES(?,?,1,?,NULL)
                    """,
                    (uid, key, reminder_default),
                )
        await db.commit()


async def get_notification_preferences(user_id: int) -> dict[str, Any]:
    async with connection() as db:
        row = await (
            await db.execute(
                "SELECT * FROM notification_preferences WHERE user_id=?",
                (user_id,),
            )
        ).fetchone()
    if row:
        return dict(row)
    await ensure_notification_schema()
    async with connection() as db:
        row = await (
            await db.execute(
                "SELECT * FROM notification_preferences WHERE user_id=?",
                (user_id,),
            )
        ).fetchone()
    return dict(row) if row else {}


async def set_notification_pref(user_id: int, field: str, value: Any) -> None:
    allowed = {
        "enabled", "digest_enabled", "digest_time", "reminders_enabled",
        "default_reminder_minutes", "changes_mode", "weather_enabled",
        "evening_enabled", "evening_time", "quiet_start", "quiet_end",
    }
    if field not in allowed:
        raise ValueError("Unknown notification preference")
    if field in {"digest_time", "evening_time", "quiet_start", "quiet_end"}:
        raw = str(value)
        hour, minute = [int(x) for x in raw.split(":", 1)]
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError("Invalid digest time")
        value = f"{hour:02d}:{minute:02d}"
    if field == "default_reminder_minutes":
        value = max(5, min(int(value), 24 * 60))
    async with connection() as db:
        await db.execute(
            f"""
            INSERT INTO notification_preferences(user_id,{field})
            VALUES(?,?)
            ON CONFLICT(user_id) DO UPDATE SET
              {field}=excluded.{field},updated_at=CURRENT_TIMESTAMP
            """,
            (user_id, value),
        )
        await db.commit()


async def shift_digest_time(user_id: int, delta_minutes: int) -> str:
    prefs = await get_notification_preferences(user_id)
    raw = prefs.get("digest_time") or "07:00"
    hour, minute = [int(x) for x in raw.split(":", 1)]
    total = (hour * 60 + minute + int(delta_minutes)) % (24 * 60)
    value = f"{total // 60:02d}:{total % 60:02d}"
    await set_notification_pref(user_id, "digest_time", value)
    return value


async def list_person_notification_preferences(user_id: int) -> list[dict[str, Any]]:
    await ensure_notification_schema()
    async with connection() as db:
        rows = await (
            await db.execute(
                """
                SELECT p.id,p.name,p.kind,COALESCE(n.enabled,1) enabled
                FROM people p
                LEFT JOIN notification_person_preferences n
                  ON n.person_id=p.id AND n.user_id=?
                WHERE p.active=1
                ORDER BY p.name
                """,
                (user_id,),
            )
        ).fetchall()
    return [dict(r) for r in rows]


async def toggle_person_notifications(user_id: int, person_id: int) -> bool:
    async with connection() as db:
        row = await (
            await db.execute(
                """
                SELECT COALESCE(n.enabled,1) enabled
                FROM people p
                LEFT JOIN notification_person_preferences n
                  ON n.person_id=p.id AND n.user_id=?
                WHERE p.id=? AND p.active=1
                """,
                (user_id, person_id),
            )
        ).fetchone()
        if not row:
            raise ValueError("Person not found")
        new_value = 0 if int(row["enabled"]) else 1
        await db.execute(
            """
            INSERT INTO notification_person_preferences(user_id,person_id,enabled)
            VALUES(?,?,?)
            ON CONFLICT(user_id,person_id) DO UPDATE SET enabled=excluded.enabled
            """,
            (user_id, person_id, new_value),
        )
        await db.commit()
    return bool(new_value)


async def list_category_notification_preferences(user_id: int) -> list[dict[str, Any]]:
    await ensure_notification_schema()
    async with connection() as db:
        rows = await (
            await db.execute(
                """
                SELECT c.category_key,c.display_name,
                       COALESCE(n.digest_enabled,1) digest_enabled,
                       COALESCE(n.reminder_enabled,1) reminder_enabled,
                       n.reminder_minutes
                FROM categories c
                LEFT JOIN notification_category_preferences n
                  ON n.category_key=c.category_key AND n.user_id=?
                ORDER BY c.is_system DESC,c.display_name
                """,
                (user_id,),
            )
        ).fetchall()
    return [dict(r) for r in rows]


async def toggle_category_pref(user_id: int, category_key: str, field: str) -> bool:
    if field not in {"digest_enabled", "reminder_enabled"}:
        raise ValueError("Unsupported category preference")
    async with connection() as db:
        exists = await (
            await db.execute(
                "SELECT 1 FROM categories WHERE category_key=?",
                (category_key,),
            )
        ).fetchone()
        if not exists:
            raise ValueError("Unknown category")
        row = await (
            await db.execute(
                f"""
                SELECT {field} FROM notification_category_preferences
                WHERE user_id=? AND category_key=?
                """,
                (user_id, category_key),
            )
        ).fetchone()
        current = int(row[field]) if row else 1
        new_value = 0 if current else 1
        await db.execute(
            f"""
            INSERT INTO notification_category_preferences(user_id,category_key,{field})
            VALUES(?,?,?)
            ON CONFLICT(user_id,category_key) DO UPDATE SET {field}=excluded.{field}
            """,
            (user_id, category_key, new_value),
        )
        await db.commit()
    return bool(new_value)


async def set_category_reminder_minutes(user_id: int, category_key: str, minutes: int | None) -> None:
    if minutes is not None:
        minutes = max(5, min(int(minutes), 24 * 60))
    async with connection() as db:
        await db.execute(
            """
            INSERT INTO notification_category_preferences(
              user_id,category_key,digest_enabled,reminder_enabled,reminder_minutes
            ) VALUES(?,?,1,1,?)
            ON CONFLICT(user_id,category_key) DO UPDATE SET reminder_minutes=excluded.reminder_minutes
            """,
            (user_id, category_key, minutes),
        )
        await db.commit()


async def weather_pending_users(target_date: date) -> list[int]:
    """Only opted-in users with an eligible retry. Pre-filter; claim is authoritative.

    No network call when every claim is sent, recently attempted, or exhausted.
    """
    settings = get_settings()
    dedupe = f"weather:{target_date.isoformat()}"
    stale = max(1, int(settings.notification_retry_stale_minutes))
    attempts = max(1, int(settings.notification_max_attempts))
    async with connection() as db:
        rows = await (await db.execute(
            """
            SELECT u.telegram_user_id
            FROM users u
            JOIN notification_preferences p ON p.user_id=u.telegram_user_id
            LEFT JOIN notification_deliveries d
              ON d.user_id=u.telegram_user_id AND d.dedupe_key=?
            WHERE u.active=1 AND p.enabled=1 AND p.weather_enabled=1
              AND (d.id IS NULL OR
                   (d.status IN ('claimed', 'failed')
                    AND COALESCE(d.attempt_count,0) < ?
                    AND (d.attempted_at IS NULL OR d.attempted_at < datetime('now', ?))))
            """, (dedupe, attempts, f"-{stale} minutes"),
        )).fetchall()
    return [int(row["telegram_user_id"]) for row in rows]


async def notification_users() -> list[int]:
    async with connection() as db:
        rows = await (
            await db.execute(
                """
                SELECT u.telegram_user_id
                FROM users u
                JOIN notification_preferences n ON n.user_id=u.telegram_user_id
                WHERE u.active=1 AND n.enabled=1
                """
            )
        ).fetchall()
    return [int(r["telegram_user_id"]) for r in rows]


async def user_people_set(user_id: int) -> set[str] | None:
    """None: no explicit person preferences (legacy/default all).

    Empty set: preferences exist, but every person is disabled. Do NOT treat
    that as 'all people'; this is an important recipient-privacy invariant.
    """
    async with connection() as db:
        count = await (
            await db.execute(
                "SELECT COUNT(*) AS c FROM notification_person_preferences WHERE user_id=?",
                (user_id,),
            )
        ).fetchone()
        if count is None or int(count["c"]) == 0:
            return None
        rows = await (
            await db.execute(
                """
                SELECT p.name
                FROM notification_person_preferences n
                JOIN people p ON p.id=n.person_id
                WHERE n.user_id=? AND n.enabled=1 AND p.active=1
                """,
                (user_id,),
            )
        ).fetchall()
    return {str(r["name"]).casefold() for r in rows}


async def user_category_map(user_id: int) -> dict[str, dict[str, Any]]:
    async with connection() as db:
        rows = await (
            await db.execute(
                """
                SELECT c.category_key,
                       COALESCE(n.digest_enabled,1) digest_enabled,
                       COALESCE(n.reminder_enabled,1) reminder_enabled,
                       n.reminder_minutes
                FROM categories c
                LEFT JOIN notification_category_preferences n
                  ON n.category_key=c.category_key AND n.user_id=?
                """,
                (user_id,),
            )
        ).fetchall()
    return {str(r["category_key"]): dict(r) for r in rows}


async def claim_notification(
    user_id: int,
    *,
    notification_type: str,
    dedupe_key: str,
    scheduled_for: str | None = None,
    entity_type: str | None = None,
    entity_id: int | None = None,
) -> bool:
    """Claim with stale/failed retry.

    This intentionally provides at-least-once semantics: a crash after Telegram
    accepted the message but before mark_sent can cause one duplicate, but a
    crash before send no longer loses the reminder forever.
    """
    settings = get_settings()
    stale = max(1, int(settings.notification_retry_stale_minutes))
    max_attempts = max(1, int(settings.notification_max_attempts))
    async with connection() as db:
        try:
            await db.execute("BEGIN IMMEDIATE")
            row = await (await db.execute(
                "SELECT status,attempted_at,COALESCE(attempt_count,0) attempt_count FROM notification_deliveries WHERE user_id=? AND dedupe_key=?",
                (user_id, dedupe_key),
            )).fetchone()
            if not row:
                await db.execute(
                    """
                    INSERT INTO notification_deliveries(
                      user_id,notification_type,dedupe_key,scheduled_for,entity_type,entity_id,status,attempt_count
                    ) VALUES(?,?,?,?,?,?,'claimed',1)
                    """,
                    (user_id, notification_type, dedupe_key, scheduled_for, entity_type, entity_id),
                )
                await db.commit()
                return True
            if row["status"] == "sent" or int(row["attempt_count"] or 0) >= max_attempts:
                await db.rollback()
                return False
            cutoff = await (await db.execute("SELECT datetime('now', ?) cutoff", (f"-{stale} minutes",))).fetchone()
            if row["status"] in {"claimed", "failed"} and row["attempted_at"] and row["attempted_at"] >= cutoff["cutoff"]:
                await db.rollback()
                return False
            await db.execute(
                """
                UPDATE notification_deliveries
                SET status='claimed',attempted_at=CURRENT_TIMESTAMP,last_error=NULL,
                    attempt_count=COALESCE(attempt_count,0)+1,
                    notification_type=?,scheduled_for=?,entity_type=?,entity_id=?
                WHERE user_id=? AND dedupe_key=?
                """,
                (notification_type, scheduled_for, entity_type, entity_id, user_id, dedupe_key),
            )
            await db.commit()
            return True
        except Exception:
            await db.rollback()
            raise


async def mark_notification_sent(user_id: int, dedupe_key: str) -> None:
    # Transient SQLite locks after Telegram success should be retried immediately.
    # This reduces, but cannot remove, the unavoidable HTTP/SQLite dual-write gap.
    import asyncio
    import sqlite3
    for attempt in range(3):
        try:
            async with connection() as db:
                await db.execute(
                    """
                    UPDATE notification_deliveries
                    SET status='sent',sent_at=CURRENT_TIMESTAMP,last_error=NULL
                    WHERE user_id=? AND dedupe_key=?
                    """,
                    (user_id, dedupe_key),
                )
                await db.commit()
            return
        except (sqlite3.OperationalError,) as exc:
            if 'locked' not in str(exc).lower() or attempt == 2:
                raise
            await asyncio.sleep(0.15 * (attempt + 1))


async def mark_notification_failed(user_id: int, dedupe_key: str, error: str) -> None:
    async with connection() as db:
        await db.execute(
            """
            UPDATE notification_deliveries
            SET status='failed',last_error=?
            WHERE user_id=? AND dedupe_key=?
            """,
            ("delivery_failed", user_id, dedupe_key),
        )
        await db.commit()


def _time_tuple(value: str | None) -> tuple[int, int]:
    raw = value or "07:00"
    try:
        h, m = [int(x) for x in raw.split(":", 1)]
        return h, m
    except Exception:
        return 7, 0


async def filtered_agenda_for_user(user_id: int, target: date, *, for_digest: bool = True) -> list[AgendaItem]:
    people = await user_people_set(user_id)
    cats = await user_category_map(user_id)
    items = await agenda_for_date(target)
    out: list[AgendaItem] = []
    for item in items:
        if people is not None and item.person.casefold() not in people and item.person != "Семья":
            continue
        key = category_key_for_value(item.category)
        pref = cats.get(key, {})
        flag = pref.get("digest_enabled", 1) if for_digest else pref.get("reminder_enabled", 1)
        if int(flag or 0):
            out.append(item)
    return out


async def build_user_digest(user_id: int, target: date) -> str:
    from .formatting import format_agenda, format_change_rows
    items = await filtered_agenda_for_user(user_id, target, for_digest=True)
    text = format_agenda(
        items,
        target,
        title=f"☀️ План на сегодня — {target.strftime('%d.%m.%Y')}",
    )
    prefs = await get_notification_preferences(user_id)
    if prefs.get("changes_mode") == "digest":
        async with connection() as db:
            rows = await (
                await db.execute(
                    """
                    SELECT * FROM audit_log
                    WHERE created_at>=datetime('now','-24 hours')
                    ORDER BY id DESC LIMIT 50
                    """
                )
            ).fetchall()
        if rows:
            people = await user_people_set(user_id)
            cats = await user_category_map(user_id)
            selected = []
            for raw in rows:
                row = dict(raw)
                person, category = audit_person_and_category(row)
                if person and person != "Семья" and people is not None and person.casefold() not in people:
                    continue
                if category:
                    key = category_key_for_value(category)
                    if not int(cats.get(key, {}).get("digest_enabled", 1) or 0):
                        continue
                selected.append(row)
                if len(selected) >= 12:
                    break
            if selected:
                text += "\n\n🔄 Изменения за последние сутки:\n" + format_change_rows(selected)
    return text


async def due_digest_users(now: datetime) -> list[int]:
    result: list[int] = []
    for uid in await notification_users():
        prefs = await get_notification_preferences(uid)
        if not int(prefs.get("digest_enabled") or 0):
            continue
        h, m = _time_tuple(prefs.get("digest_time"))
        if due_in_window(now, f"{h:02d}:{m:02d}", 120) and not _recipient_quiet(now, prefs):
            result.append(uid)
    return result


async def due_reminders_for_user(user_id: int, now: datetime) -> list[tuple[AgendaItem, int, datetime]]:
    prefs = await get_notification_preferences(user_id)
    if _recipient_quiet(now, prefs):
        return []
    if not int(prefs.get("reminders_enabled") or 0):
        return []

    people = await user_people_set(user_id)
    cats = await user_category_map(user_id)
    # Both global and per-category lead times are limited to 24 hours.
    # Include tomorrow when any configured lead time reaches across midnight.
    max_minutes = max(
        [int(prefs.get("default_reminder_minutes") or 60)]
        + [int(cp["reminder_minutes"]) for cp in cats.values() if cp.get("reminder_minutes") is not None]
    )
    items = await agenda_for_date(now.date())
    if (now + timedelta(minutes=min(1440, max_minutes))).date() > now.date():
        items.extend(await agenda_for_date(now.date() + timedelta(days=1)))
    out: list[tuple[AgendaItem, int, datetime]] = []
    for item in items:
        if not item.start_time:
            continue
        if people is not None and item.person.casefold() not in people and item.person != "Семья":
            continue
        key = category_key_for_value(item.category)
        cp = cats.get(key, {})
        if not int(cp.get("reminder_enabled") or 0):
            continue
        minutes = cp.get("reminder_minutes")
        if minutes is None:
            minutes = int(prefs.get("default_reminder_minutes") or 60)
        event_dt = datetime.fromisoformat(f"{item.item_date}T{item.start_time}").replace(tzinfo=now.tzinfo)
        remind_at = event_dt - timedelta(minutes=int(minutes))
        # Catch-up until event start if server/network was briefly unavailable.
        if remind_at <= now < event_dt:
            out.append((item, int(minutes), event_dt))
    return out


def reminder_text(item: AgendaItem, minutes: int, now: datetime, event_dt: datetime) -> str:
    remaining = max(1, int((event_dt - now).total_seconds() // 60))
    return (
        f"🔔 Напоминание\n\n"
        f"{category_marker(item.category)} {activity_icon(item.category_key or item.category)} "
        f"{item.title}\n"
        f"👤 {item.person}\n"
        f"🕐 {item.start_time}"
        + (f"–{item.end_time}" if item.end_time else "")
        + (f"\n📍 {item.location}" if item.location else "")
        + f"\n\nДо начала примерно {remaining} мин."
    )


async def recent_audit_rows(minutes: int = 10, *, after_id: int = 0, limit: int = 200) -> list[dict[str, Any]]:
    """Keyset page. Never load the whole 12-hour audit window per user."""
    minutes = max(1, min(int(minutes), 1440))
    limit = max(1, min(int(limit), 500))
    async with connection() as db:
        rows = await (
            await db.execute(
                """
                SELECT * FROM audit_log
                WHERE id > ? AND created_at >= datetime('now', ?)
                ORDER BY id ASC LIMIT ?
                """,
                (max(0, int(after_id)), f"-{minutes} minutes", limit),
            )
        ).fetchall()
    return [dict(r) for r in rows]


async def read_change_cursor(user_id: int) -> int:
    async with connection() as db:
        row = await (await db.execute(
            "SELECT last_audit_id FROM notification_change_cursors WHERE user_id=?", (user_id,)
        )).fetchone()
    return int(row['last_audit_id']) if row else 0


async def advance_change_cursor(user_id: int, audit_id: int) -> None:
    """Only call after preceding rows are excluded, sent or terminally exhausted."""
    if audit_id <= 0:
        return
    async with connection() as db:
        await db.execute(
            """INSERT INTO notification_change_cursors(user_id,last_audit_id) VALUES(?,?)
            ON CONFLICT(user_id) DO UPDATE SET
              last_audit_id=MAX(notification_change_cursors.last_audit_id,excluded.last_audit_id)
            """, (user_id, audit_id),
        )
        await db.commit()


async def change_delivery_status(user_id: int, dedupe_key: str) -> str | None:
    async with connection() as db:
        row = await (await db.execute(
            "SELECT status FROM notification_deliveries WHERE user_id=? AND dedupe_key=?",
            (user_id, dedupe_key),
        )).fetchone()
    return str(row['status']) if row else None


async def change_delivery_is_exhausted(user_id: int, dedupe_key: str) -> bool:
    """Terminal failures must not block later alerts; a fresh claim still may send."""
    settings = get_settings()
    attempts = max(1, int(settings.notification_max_attempts))
    stale = max(1, int(settings.notification_retry_stale_minutes))
    async with connection() as db:
        row = await (await db.execute(
            """SELECT 1 FROM notification_deliveries
               WHERE user_id=? AND dedupe_key=? AND COALESCE(attempt_count,0)>=?
                 AND (status='failed' OR (status='claimed' AND
                      (attempted_at IS NULL OR attempted_at < datetime('now', ?))))""",
            (user_id, dedupe_key, attempts, f"-{stale} minutes"),
        )).fetchone()
    return bool(row)


def change_matches_preferences(row: dict[str, Any], people: set[str] | None,
                               categories: dict[str, dict[str, Any]]) -> bool:
    person, category = audit_person_and_category(row)
    if person and person != 'Семья' and people is not None and person.casefold() not in people:
        return False
    if category:
        key = category_key_for_value(category)
        if not int(categories.get(key, {}).get('digest_enabled', 1) or 0):
            return False
    return True


def audit_person_and_category(row: dict[str, Any]) -> tuple[str | None, str | None]:
    for field in ("after_json", "before_json"):
        raw = row.get(field)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        person = data.get("person")
        category = data.get("category") or data.get("category_key")
        if person or category:
            return person, category
    return None, None


async def should_notify_change(user_id: int, row: dict[str, Any]) -> bool:
    prefs = await get_notification_preferences(user_id)
    if prefs.get("changes_mode") != "immediate":
        return False
    person, category = audit_person_and_category(row)
    people = await user_people_set(user_id)
    if person and person != "Семья" and people is not None and person.casefold() not in people:
        return False
    if category:
        cats = await user_category_map(user_id)
        key = category_key_for_value(category)
        # Category enabled for digest is also the "tracked" category for changes.
        if not int(cats.get(key, {}).get("digest_enabled", 1) or 0):
            return False
    return True


async def due_evening_users(now: datetime) -> list[int]:
    result = []
    for uid in await notification_users():
        p = await get_notification_preferences(uid)
        if int(p.get('evening_enabled') or 0) and due_in_window(now, str(p.get('evening_time') or '20:30'), 45):
            if not _recipient_quiet(now, p):
                result.append(uid)
    return result


async def recipient_is_quiet(user_id: int, now: datetime) -> bool:
    p = await get_notification_preferences(user_id)
    return _recipient_quiet(now, p)


async def cleanup_notification_deliveries(days: int = 45) -> None:
    async with connection() as db:
        await db.execute(
            "DELETE FROM notification_deliveries WHERE attempted_at<datetime('now', ?)",
            (f"-{max(7,int(days))} days",),
        )
        await db.commit()



async def due_period_notifications_for_user(
    user_id: int,
    now: datetime,
) -> list[tuple[dict[str, Any], str]]:
    """Return vacation/school-holiday start/end notifications.

    Day-before is preferred. If the service was unavailable, the same dedupe key
    allows one catch-up notification on the actual start/end day.
    """
    prefs = await get_notification_preferences(user_id)
    if not int(prefs.get("reminders_enabled") or 0):
        return []

    if _recipient_quiet(now, prefs):
        return []
    people = await user_people_set(user_id)
    cats = await user_category_map(user_id)
    today = now.date()
    tomorrow = today + timedelta(days=1)

    async with connection() as db:
        rows = await (
            await db.execute(
                """
                SELECT e.id,e.person_id,COALESCE(p.name,'Семья') person,e.category,e.category_key,e.title,
                       e.event_date,e.end_date,e.source
                FROM events e LEFT JOIN people p ON p.id=e.person_id
                WHERE e.category_key IN ('vacation','school_holiday')
                  AND e.status='active' AND e.deleted_at IS NULL
                  AND (
                    e.event_date IN (?,?)
                    OR COALESCE(e.end_date,e.event_date) IN (?,?)
                  )
                ORDER BY e.event_date,e.id
                """,
                (today.isoformat(), tomorrow.isoformat(), today.isoformat(), tomorrow.isoformat()),
            )
        ).fetchall()

    filtered: list[dict[str, Any]] = []
    for raw in rows:
        row = dict(raw)
        if people is not None and str(row["person"]).casefold() not in people and row["person"] != "Семья":
            continue
        cp = cats.get(str(row["category_key"]), {})
        if not int(cp.get("reminder_enabled", 1) or 0):
            continue
        filtered.append(row)

    grouped: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for row in filtered:
        if row["category_key"] == "school_holiday" and row.get("source"):
            group_token = str(row["source"])
        else:
            group_token = str(row["id"])
        key = (
            str(row["category_key"]),
            group_token,
            str(row["event_date"]),
            str(row["end_date"] or row["event_date"]),
        )
        grouped.setdefault(key, []).append(row)

    out: list[tuple[dict[str, Any], str]] = []
    for (category_key, group_token, _, _), group in grouped.items():
        row = dict(group[0])
        row["person"] = " и ".join(sorted({str(x["person"]) for x in group}))
        row["dedupe_token"] = group_token
        start = date.fromisoformat(str(row["event_date"]))
        end = date.fromisoformat(str(row["end_date"] or row["event_date"]))
        if start in {today, tomorrow}:
            out.append((row, "start"))
        if end in {today, tomorrow} and end != start:
            out.append((row, "end"))
    return out


def period_notification_text(row: dict[str, Any], kind: str, now: datetime) -> str:
    start = date.fromisoformat(str(row["event_date"]))
    end = date.fromisoformat(str(row["end_date"] or row["event_date"]))
    is_today = (start if kind == "start" else end) == now.date()
    key = str(row["category_key"])
    icon, label = CATEGORY_UI.get(key, ("📌", row.get("category") or "Период"))
    who = row.get("person") or "—"
    if kind == "start":
        lead = "начинается сегодня" if is_today else "начинается завтра"
    else:
        lead = "заканчивается сегодня" if is_today else "заканчивается завтра"
    return (
        f"🔔 {icon} {label} {lead}\n\n"
        f"👤 {who}\n"
        f"📅 {start.strftime('%d.%m.%Y')}–{end.strftime('%d.%m.%Y')}"
    )
