"""Offline regression checks of submitted subset without importing the full bot."""
from __future__ import annotations
import ast
import asyncio
from datetime import date, datetime
import logging
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]


def pending_sql() -> str:
    tree = ast.parse((ROOT / 'app/notifications.py').read_text(encoding='utf-8'))
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'weather_pending_users')
    sql = [n.value for n in ast.walk(fn) if isinstance(n, ast.Constant) and isinstance(n.value, str)
           and 'SELECT u.telegram_user_id' in n.value]
    assert len(sql) == 1, 'Cannot locate actual weather_pending_users SQL'
    return sql[0]


def tick_function(namespace: dict):
    tree = ast.parse((ROOT / 'app/main.py').read_text(encoding='utf-8'))
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'weather_notification_tick')
    code = compile(ast.fix_missing_locations(ast.Module(body=[fn], type_ignores=[])), '<extracted weather_notification_tick>', 'exec')
    exec(code, namespace)
    return namespace['weather_notification_tick']


class SqlEligibilityTests(unittest.TestCase):
    def test_sql_eligible_opt_in_retry_and_attempt_cap(self):
        sql = pending_sql()
        conn = sqlite3.connect(':memory:')
        conn.execute('CREATE TABLE users(telegram_user_id INTEGER PRIMARY KEY, active INTEGER)')
        conn.execute('CREATE TABLE notification_preferences(user_id INTEGER, enabled INTEGER, weather_enabled INTEGER)')
        conn.execute('CREATE TABLE notification_deliveries(id INTEGER PRIMARY KEY, user_id INTEGER, dedupe_key TEXT, status TEXT, attempt_count INTEGER, attempted_at TEXT)')
        for uid in range(1, 8):
            conn.execute('INSERT INTO users VALUES (?,1)', (uid,))
            conn.execute('INSERT INTO notification_preferences VALUES (?,1,?)', (uid, int(uid!=2)))
        key = 'weather:2026-10-10'
        vals = [
            (3, key, 'sent', 1, 'old'),
            (4, key, 'failed', 3, 'old'),
            (5, key, 'failed', 1, 'recent'),
            (6, key, 'failed', 1, 'old'),
            (7, key, 'claimed', 2, 'recent'),
        ]
        for uid, key, status, count, age in vals:
            ts = conn.execute("SELECT datetime('now', ?) ", ('-60 minutes' if age == 'old' else '-1 minutes',)).fetchone()[0]
            conn.execute('INSERT INTO notification_deliveries(user_id,dedupe_key,status,attempt_count,attempted_at) VALUES(?,?,?,?,?)', (uid,key,status,count,ts))
        results = conn.execute(sql, ('weather:2026-10-10', 3, '-15 minutes')).fetchall()
        self.assertEqual(sorted(u[0] for u in results), [1, 6])
        conn.close()


class SchedulerBehaviourTests(unittest.TestCase):
    def make_tick(self, *, weather_error=False, send_error=False, mark_error=False):
        state = {'claims': [], 'sent': [], 'failed': [], 'calls': 0}
        class Bot:
            async def send_message(self, uid, text):
                state['calls'] += 1
                if send_error: raise RuntimeError('telegram refused')
                state['sent'].append((uid,text))
        async def pending(day): return [101]
        async def claim(uid, **kwargs):
            state['claims'].append(uid)
            return True
        async def wx(settings, now, **kwargs):
            state['bmx_argument'] = kwargs.get('bmx_today')
            if weather_error: raise ValueError('source down')
            return 'forecast'
        async def agenda(day): return []
        async def quiet(uid, now): return False
        async def sent(uid,dedupe):
            if mark_error: raise OSError('disk failure')
            state.setdefault('marked', []).append(uid)
        async def failed(uid,dedupe,code):
            state['failed'].append((uid,code))
        ns = {'asyncio': asyncio, 'log': logging.getLogger('wx.offline'),
              'settings': SimpleNamespace(allowed_ids={101}),
              'weather_retry_remaining': lambda *a: 0,
              'weather_pending_users': pending,
              'recipient_is_quiet': quiet,
              'claim_notification': claim,
              'weather_text': wx,
              'agenda_for_date': agenda,
              'category_key_for_value': lambda value: value.casefold(),
              're': __import__('re'),
              'mark_notification_sent': sent,
              'mark_notification_failed': failed}
        return tick_function(ns), Bot(), state

    def test_weather_failed_fetch_marks_claim_not_send(self):
        tick, bot, state = self.make_tick(weather_error=True)
        asyncio.run(tick(bot, datetime(2026,10,10,6,tzinfo=ZoneInfo('Europe/Moscow'))))
        self.assertEqual(state['claims'], [101])
        self.assertEqual(state['calls'], 0)
        self.assertEqual(state['failed'], [(101, 'WEATHER_FETCH_FAILED')])

    def test_successful_send_then_db_error_not_treated_as_send_error(self):
        tick, bot, state = self.make_tick(mark_error=True)
        asyncio.run(tick(bot, datetime(2026,10,10,6,tzinfo=ZoneInfo('Europe/Moscow'))))
        self.assertEqual(state['calls'], 1)
        self.assertEqual(state['failed'], [])

    def test_send_error_is_reported_as_failure(self):
        tick, bot, state = self.make_tick(send_error=True)
        asyncio.run(tick(bot, datetime(2026,10,10,6,tzinfo=ZoneInfo('Europe/Moscow'))))
        self.assertEqual(state['failed'], [(101, 'WEATHER_SEND_FAILED')])

    def test_no_pending_does_not_fetch(self):
        tick, bot, state = self.make_tick()
        ns = tick.__globals__
        async def empty(day): return []
        ns['weather_pending_users'] = empty
        asyncio.run(tick(bot, datetime(2026,10,10,6,tzinfo=ZoneInfo('Europe/Moscow'))))
        self.assertEqual(state['claims'], [])
        self.assertEqual(state['calls'], 0)
