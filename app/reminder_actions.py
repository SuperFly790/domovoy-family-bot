"""Secure per-recipient reminder actions, separate from proposal/event mutations."""
from __future__ import annotations
import time
from datetime import datetime
from .db import connection


async def delivery_id(user_id: int, key: str, text: str) -> int | None:
    async with connection() as db:
        await db.execute("UPDATE notification_deliveries SET message_text=? WHERE user_id=? AND dedupe_key=? AND notification_type='reminder'", (text[:1500], user_id, key))
        row = await (await db.execute("SELECT id FROM notification_deliveries WHERE user_id=? AND dedupe_key=? AND notification_type='reminder'", (user_id, key))).fetchone()
        await db.commit()
    return int(row['id']) if row else None


async def act_on_reminder(user_id: int, delivery: int, action: str) -> tuple[bool, str]:
    if action not in {'s15','s30','done','open'}:
        return False, 'Некорректное действие'
    async with connection() as db:
        await db.execute('BEGIN IMMEDIATE')
        row = await (await db.execute("SELECT * FROM notification_deliveries WHERE id=? AND user_id=? AND notification_type='reminder'", (delivery, user_id))).fetchone()
        if not row:
            await db.rollback(); return False, 'Напоминание недоступно'
        item = dict(row)
        if action == 'open':
            await db.rollback(); return True, (item.get('message_text') or 'Напоминание')
        if int(item.get('acknowledged') or 0):
            await db.rollback(); return False, 'Уже отмечено'
        if action == 'done':
            await db.execute('UPDATE notification_deliveries SET acknowledged=1,snooze_epoch=NULL WHERE id=? AND user_id=?', (delivery,user_id))
            await db.commit(); return True, '✅ Отмечено как выполненное'
        try:
            scheduled = datetime.fromisoformat(str(item['scheduled_for']))
            remaining = scheduled.timestamp()-time.time()
        except (ValueError, TypeError, KeyError):
            await db.rollback(); return False, 'Время события неизвестно'
        seconds = 900 if action == 's15' else 1800
        if remaining <= seconds + 30:
            await db.rollback(); return False, 'Слишком близко к началу события'
        target = int(time.time()) + seconds
        await db.execute('UPDATE notification_deliveries SET snooze_epoch=? WHERE id=? AND user_id=?', (target, delivery, user_id))
        await db.commit(); return True, f'⏰ Отложено на {seconds//60} минут'


def same_occurrence_still_exists(reminder: dict, agenda: list) -> bool:
    """Suppress a snoozed alert if its event was cancelled, moved or unsubscribed."""
    try:
        dt = datetime.fromisoformat(str(reminder['scheduled_for']))
        return any(item.source_type == reminder['entity_type']
                   and int(item.source_id) == int(reminder['entity_id'])
                   and item.start_time == dt.strftime('%H:%M')
                   and item.item_date == dt.date().isoformat() for item in agenda)
    except (ValueError, TypeError, KeyError):
        return False


async def due_snoozes(user_id: int, now: datetime) -> list[dict]:
    async with connection() as db:
        rows = await (await db.execute("""
            SELECT d.* FROM notification_deliveries d
            JOIN notification_preferences p ON p.user_id=d.user_id
            WHERE d.user_id=? AND d.notification_type='reminder' AND d.status='sent'
              AND d.acknowledged=0 AND d.snooze_epoch IS NOT NULL AND d.snooze_epoch<=?
              AND p.enabled=1 AND p.reminders_enabled=1 LIMIT 30
        """, (user_id, int(now.timestamp())))).fetchall()
    # Never remind after the event start following a long outage.
    out = []
    for row in rows:
        item = dict(row)
        try:
            if datetime.fromisoformat(str(item['scheduled_for'])).timestamp() > now.timestamp():
                out.append(item)
        except (TypeError, ValueError):
            continue
    from .notifications import filtered_agenda_for_user
    day_cache = {}
    valid = []
    for row in out:
        day = datetime.fromisoformat(str(row['scheduled_for'])).date()
        if day not in day_cache:
            day_cache[day] = await filtered_agenda_for_user(user_id, day, for_digest=False)
        if same_occurrence_still_exists(row, day_cache[day]):
            valid.append(row)
    return valid


async def clear_delivered_snooze(user_id: int, delivery_id: int, snooze_epoch: int) -> None:
    """Clear only the delivered request; don't cancel a newer snooze."""
    async with connection() as db:
        await db.execute(
            "UPDATE notification_deliveries SET snooze_epoch=NULL "
            "WHERE id=? AND user_id=? AND snooze_epoch=?",
            (delivery_id, user_id, snooze_epoch),
        )
        await db.commit()
