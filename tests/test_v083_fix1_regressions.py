"""Offline regressions for audited v0.8.3 source candidate FIX1.

Tests that require live Telegram/SQLite remain for Windows acceptance.
"""
from datetime import date, datetime
from types import SimpleNamespace
import ast
import asyncio
from pathlib import Path
import unittest

from app.conflicts import conflict_warnings, draft_days
from app.notification_rules import in_quiet_hours

ROOT = Path(__file__).resolve().parents[1]


def recurring(start='2026-11-10', weekdays=None, end=None):
    return SimpleNamespace(
        resolved_date=start, resolved_valid_until=end,
        intent=SimpleNamespace(
            intent=SimpleNamespace(value='create_recurring'),
            weekdays=weekdays or [1, 3], weekday=None,
            person='Тимур', title='BMX', start_time='16:00', end_time='17:00',
        ),
    )


class Fix1RegressionTests(unittest.TestCase):
    def test_future_recurring_starts_in_own_window(self):
        p=recurring()
        days=draft_days(p,date(2026,10,11))
        self.assertTrue(days)
        self.assertGreaterEqual(min(days), date(2026,11,10))
        self.assertTrue(all(d.weekday() in (1,3) for d in days))

    def test_future_recurring_respects_until(self):
        p=recurring(end='2026-11-13')
        days=draft_days(p,date(2026,10,11))
        self.assertEqual(days,[date(2026,11,10),date(2026,11,12)])

    def test_cross_person_no_conflict(self):
        p=recurring()
        async def reader(target):
            return [SimpleNamespace(person='Нина', title='Английский',start_time='16:00',end_time='17:00')]
        self.assertEqual(asyncio.run(conflict_warnings([p],date(2026,10,11),reader)), [])

    def test_future_recurring_conflict(self):
        p=recurring()
        async def reader(target):
            return [SimpleNamespace(person='Тимур',title='Математика',start_time='16:30',end_time='17:30')]
        warnings=asyncio.run(conflict_warnings([p],date(2026,10,11),reader))
        self.assertTrue(warnings)
        self.assertIn('Математика',warnings[0])

    def test_invalid_quiet_is_fail_closed(self):
        # Extract self-contained defensive adapter to run without aiosqlite.
        tree=ast.parse((ROOT/'app/notifications.py').read_text(encoding='utf-8'))
        fun=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_recipient_quiet')
        module=ast.Module(body=[fun],type_ignores=[])
        ns={'datetime':datetime,'Any':object,'in_quiet_hours':in_quiet_hours,
            '_notification_log':SimpleNamespace(error=lambda *a:None)}
        exec(compile(ast.fix_missing_locations(module),'<isolated>','exec'),ns)
        func=ns['_recipient_quiet']
        self.assertTrue(func(datetime(2026,10,11,12),{'quiet_start':'99:99','quiet_end':'06:00'}))
        self.assertFalse(func(datetime(2026,10,11,12),{'quiet_start':'22:00','quiet_end':'06:00'}))

    def test_ui_today_does_not_reuse_hidden_person(self):
        tree=ast.parse((ROOT/'app/main.py').read_text(encoding='utf-8'))
        today=next(n for n in ast.walk(tree) if isinstance(n,ast.AsyncFunctionDef) and n.name=='today')
        body=ast.unparse(today)
        self.assertIn('agenda_for_date(target)',body)
        self.assertNotIn('_explicit_context',body)
        self.assertNotIn('clear_conversation_draft',body)

    def test_manual_import_uses_common_conflict_preview(self):
        t=(ROOT/'app/main.py').read_text(encoding='utf-8')
        self.assertIn('choice_keyboard=import_mode_keyboard(int(session["id"]))',t)
        self.assertIn('await send_batch_preview(callback.message, batch, proposal_id=proposal_id)',t)

    def test_snooze_consumed_after_send(self):
        t=(ROOT/'app/main.py').read_text(encoding='utf-8')
        self.assertIn('await clear_delivered_snooze(uid, int(reminder[\'id\']), int(reminder[\'snooze_epoch\']))', t)
        self.assertIn('AND snooze_epoch=?', (ROOT/'app/reminder_actions.py').read_text(encoding='utf-8'))

    def test_weather_cooldown_uses_family_key(self):
        t=(ROOT/'app/homeweather.py').read_text(encoding='utf-8')
        self.assertIn('prefix + ("family", b)', t)


if __name__=='__main__': unittest.main()
