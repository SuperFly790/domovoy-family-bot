"""Public preview reliability regressions; real SQLite, mocked Telegram and AI."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
from datetime import datetime, timedelta
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

from app import agenda, db, notifications, ops
from app.config import get_settings


class ReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(os.environ, {
            "BOT_TOKEN": "123456:TEST_TOKEN",
            "ADMIN_USER_ID": "1001",
            "ALLOWED_USER_IDS": "1001",
            "DATABASE_PATH": str(Path(tmp.name) / "calendar.db"),
            "ATTACHMENTS_DIR": str(Path(tmp.name) / "files"),
            "DOMOVOY_ENV_FILE": str(Path(tmp.name) / "absent.env"),
            "DEFAULT_PEOPLE": "",
            "AI_PROVIDER": "off",
            "GEMINI_API_KEY": "  synthetic-key-not-real  ",
            "FAMILY_TIMEZONE": "Europe/Moscow",
            "NOTIFICATION_MAX_ATTEMPTS": "2",
            "NOTIFICATION_RETRY_STALE_MINUTES": "5",
        }))
        get_settings.cache_clear()
        self.addCleanup(get_settings.cache_clear)
        await ops.initialize()
        self.uid = 1001
        self.a = await db.add_person("A Test")
        self.z = await db.add_person("Z Test")
        self.moment = datetime(2026, 12, 27, 23, 30, tzinfo=ZoneInfo("Europe/Moscow"))
        await notifications.set_notification_pref(self.uid, "quiet_start", "00:00")
        await notifications.set_notification_pref(self.uid, "quiet_end", "00:00")

    async def event(self, person, title, dt, start):
        async with db.connection() as conn:
            c = await conn.execute("""
                INSERT INTO events(person_id,category,title,event_date,start_time,timezone)
                VALUES(?,'sport',?,?,?,'Europe/Moscow')""",
                (person, title, str(dt), start))
            await conn.commit()
            return c.lastrowid

    async def test_midnight_reminder_uses_event_date_and_preferences(self):
        today = self.moment.date()
        tomorrow = today + timedelta(days=1)
        await self.event(self.a, "Already elapsed", today, "23:00")
        future = await self.event(self.a, "Early tomorrow", tomorrow, "00:15")
        await self.event(self.z, "Too early for reminder", tomorrow, "01:00")
        due = await notifications.due_reminders_for_user(self.uid, self.moment)
        self.assertEqual([(i.source_id, minutes, event_dt.isoformat()) for i, minutes, event_dt in due],
                         [(future, 60, "2026-12-28T00:15:00+03:00")])
        # Category-specific timing must also widen the window.
        await notifications.set_notification_pref(self.uid, "default_reminder_minutes", 10)
        self.assertEqual(await notifications.due_reminders_for_user(self.uid, self.moment), [])
        key = notifications.category_key_for_value("sport")
        await notifications.set_category_reminder_minutes(self.uid, key, 60)
        due = await notifications.due_reminders_for_user(self.uid, self.moment)
        self.assertEqual([i.source_id for i, _, _ in due], [future])
        after_midnight = self.moment + timedelta(minutes=35)
        self.assertEqual([i.source_id for i, _, _ in await notifications.due_reminders_for_user(
            self.uid, after_midnight)], [future, future+1])
        await notifications.set_notification_pref(self.uid, "quiet_start", "22:00")
        await notifications.set_notification_pref(self.uid, "quiet_end", "06:00")
        self.assertEqual(await notifications.due_reminders_for_user(self.uid, self.moment), [])

    async def test_next_activity_not_past_or_sorted_by_person(self):
        now = self.moment.replace(hour=17, minute=0)
        today = now.date()
        await self.event(self.a, "Past", today, "09:00")
        await self.event(self.a, "Later", today, "21:00")
        first = await self.event(self.z, "Sooner", today, "19:00")
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return now
        with patch.object(agenda, "datetime", Frozen):
            self.assertEqual((await agenda.next_activity(None, "sport")).source_id, first)
            self.assertEqual((await agenda.next_activity("A Test", "sport")).title, "Later")
            self.assertIsNone(await agenda.next_activity(None, "Past", days=0))

    async def test_archived_events_and_moved_instances_hidden(self):
        today = self.moment.date()
        original = today - timedelta(days=1)
        await self.event(self.a, "Archived explicit", today, "18:00")
        await self.event(self.z, "Active explicit", today, "17:00")
        async with db.connection() as conn:
            cursor = await conn.execute("""INSERT INTO schedule_templates(
                person_id,category,title,weekday,start_time,timezone)
                VALUES(?,'sport','Archived moved',?,'20:00','Europe/Moscow')""",
                (self.a, original.weekday()))
            await conn.execute("""INSERT INTO overrides(template_id,original_date,action,new_date)
                            VALUES(?,?,'move',?)""",
                            (cursor.lastrowid, str(original), str(today)))
            await conn.execute("UPDATE people SET active=0 WHERE id=?", (self.a,))
            await conn.commit()
        self.assertEqual([i.title for i in await agenda.agenda_for_date(today)], ["Active explicit"])
        self.assertEqual(await agenda.agenda_for_date(today, "A Test"), [])

    async def test_exhaustion_distinguishes_fresh_inflight_and_transient_failures(self):
        async with db.connection() as conn:
            await conn.executemany("""INSERT INTO notification_deliveries(
                user_id,notification_type,dedupe_key,status,attempt_count,attempted_at)
                VALUES(?,'change',?,?,?,datetime('now',?))""",
                [(self.uid, "change:1", "failed", 2, "-1 minute"),
                 (self.uid, "change:2", "claimed", 2, "-1 minute"),
                 (self.uid, "change:3", "claimed", 2, "-6 minutes"),
                 (self.uid, "change:4", "failed", 1, "-6 minutes"),
                 (self.uid, "change:5", "sent", 2, "-6 minutes")])
            await conn.commit()
        result = [await notifications.change_delivery_is_exhausted(self.uid, f"change:{i}") for i in range(1,7)]
        self.assertEqual(result, [True, False, True, False, False, False])
        self.assertFalse(await notifications.claim_notification(
            self.uid, notification_type="change", dedupe_key="change:1"))
        self.assertTrue(await notifications.claim_notification(
            self.uid, notification_type="change", dedupe_key="change:4"))

    async def run_tick(self, *, digest_due, reminders, changes):
        from app import main, runtime, ai
        bot = SimpleNamespace(send_message=AsyncMock())
        now = self.moment
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return now
        stubs = {
            "expire_wizards": [],
            "cleanup_old_attachments": 0,
            "cleanup_notification_deliveries": None,
            "due_digest_users": [self.uid] if digest_due else [],
            "due_reminders_for_user": reminders,
            "due_period_notifications_for_user": [],
            "due_evening_users": [],
            "due_snoozes": [],
            "recent_audit_rows": changes,
        }
        with ExitStack() as stack:
            stack.enter_context(patch.object(main, "settings", get_settings()))
            stack.enter_context(patch.object(main, "datetime", Frozen))
            stack.enter_context(patch.object(runtime, "maintenance_pending", return_value=False))
            stack.enter_context(patch.object(main, "weather_due", return_value=False))
            stack.enter_context(patch.object(main.asyncio, "sleep", new=AsyncMock(side_effect=asyncio.CancelledError)))
            stack.enter_context(patch("app.formatting.format_change_rows", side_effect=lambda rows: str([r["id"] for r in rows])))
            stack.enter_context(patch.object(main, "build_user_digest", new=AsyncMock(return_value="Deterministic calendar")))
            ai_summary = stack.enter_context(patch.object(ai, "summarize_day", new=AsyncMock(side_effect=RuntimeError("AI unavailable"))))
            for method, result in stubs.items():
                stack.enter_context(patch.object(main, method, new=AsyncMock(return_value=result)))
            with self.assertRaises(asyncio.CancelledError):
                await main.notification_loop(bot)
        ai_summary.assert_not_awaited()
        return [call.args[1] for call in bot.send_message.await_args_list]

    async def test_digest_and_reminder_sent_without_any_ai(self):
        item = agenda.AgendaItem("A Test", "sport", "Soon", "2026-12-28",
                                 "00:15", None, None, None, "event", 999)
        messages = await self.run_tick(digest_due=True,
            reminders=[(item, 60, self.moment + timedelta(minutes=45))], changes=[])
        self.assertEqual(len(messages), 2)
        self.assertIn("Deterministic calendar", messages)
        self.assertTrue(any("Soon" in m for m in messages))

    async def test_exhausted_change_does_not_hold_later_row(self):
        await notifications.set_notification_pref(self.uid, "changes_mode", "immediate")
        async with db.connection() as conn:
            await conn.execute("""INSERT INTO notification_deliveries(
                user_id,notification_type,dedupe_key,status,attempt_count,attempted_at)
                VALUES(?,'change','change:1','failed',2,datetime('now','-6 minutes'))""", (self.uid,))
            await conn.commit()
        messages = await self.run_tick(digest_due=False, reminders=[],
            changes=[{"id": 1}, {"id": 2}])
        self.assertEqual(messages, ["🔄 Изменения расписания\n\n[2]"])
        self.assertEqual(await notifications.read_change_cursor(self.uid), 2)
        self.assertEqual(await notifications.change_delivery_status(self.uid, "change:1"), "failed")
        self.assertEqual(await notifications.change_delivery_status(self.uid, "change:2"), "sent")

    async def test_polling_starts_when_optional_provider_not_ready(self):
        from app import main, runtime
        from app.ai_providers import ProviderStatus
        bot = MagicMock()
        bot.get_me = AsyncMock()
        bot.session.close = AsyncMock()
        dispatcher = MagicMock()
        dispatcher.start_polling = AsyncMock()
        status = AsyncMock(return_value=ProviderStatus("gemini", True, False, "test-model"))
        with ExitStack() as stack:
            stack.enter_context(patch.object(main, "settings", get_settings()))
            stack.enter_context(patch.object(main, "Bot", return_value=bot))
            stack.enter_context(patch.object(main, "Dispatcher", return_value=dispatcher))
            stack.enter_context(patch.object(main, "get_runtime_provider_name", new=AsyncMock(return_value="gemini")))
            stack.enter_context(patch.object(main, "provider_status", new=status))
            stack.enter_context(patch.object(main, "notification_loop", new=AsyncMock()))
            stack.enter_context(patch.object(runtime, "heartbeat", new=AsyncMock()))
            await main.main()
        status.assert_awaited_once_with("gemini", live=False)
        bot.get_me.assert_awaited_once()
        dispatcher.start_polling.assert_awaited_once()
        bot.session.close.assert_awaited_once()

    async def test_gemini_key_and_transport_form_redacted(self):
        from app.runtime import redact
        self.assertNotIn("synthetic-key-not-real", redact("header: synthetic-key-not-real"))
        self.assertNotIn("synthetic-key-not-real", redact("header:  synthetic-key-not-real  "))
