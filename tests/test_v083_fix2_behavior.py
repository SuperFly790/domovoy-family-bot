"""FIX2 behavioral checks. Real pure code + mocked Telegram + isolated in-memory SQLite.

No credentials, network, aiogram or production DB needed.
"""
from __future__ import annotations
import ast
import asyncio
import json
import sqlite3
import sys
import types
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from zoneinfo import ZoneInfo
from app.conflicts import conflict_warnings, draft_days, replacement_removes_saved

ROOT = Path(__file__).resolve().parents[1]


def isolated_functions(path, function_names, namespace):
    tree = ast.parse((ROOT / path).read_text(encoding='utf8'))
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in function_names]
    assert len(nodes) == len(function_names), (path, function_names)
    mod = ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),*nodes], type_ignores=[])
    exec(compile(ast.fix_missing_locations(mod),str(path),'exec'),namespace)
    return namespace


def recurring(start, until=None):
    return NS(resolved_date=start, resolved_valid_until=until, intent=NS(
        intent=NS(value='create_recurring'), weekdays=[0, 2], weekday=None,
        person='Нина', title='Английский', category='english',start_time='15:00',end_time='16:00'))


class ConflictBehavior(unittest.TestCase):
    def test_past_recurring_skips_elapsed_occurrences(self):
        result=draft_days(recurring('2026-10-01'), date(2026,10,11))
        self.assertTrue(result)
        self.assertGreaterEqual(min(result),date(2026,10,11))
        self.assertLessEqual(max(result),date(2026,10,24))

    def test_past_recurring_expired_has_no_occurrences(self):
        self.assertEqual(draft_days(recurring('2026-10-01','2026-10-05'),date(2026,10,11)),[])

    def test_future_recurring_keeps_full_initial_horizon(self):
        result=draft_days(recurring('2026-12-01'),date(2026,10,11))
        self.assertTrue(result)
        self.assertGreaterEqual(min(result),date(2026,12,1))
        self.assertLessEqual(max(result),date(2026,12,14))

    def test_replace_filters_only_matching_saved_category_and_date(self):
        # Categories module normally loads application DB; fake classifier checks
        # the actual replacement filtering logic without aiosqlite.
        categories=types.ModuleType('app.categories')
        categories.category_key_for_value=lambda v: {'Английский':'english','Велоспорт':'bmx'}.get(v,v)
        batch=NS(import_mode='replace',items=[NS(intent=NS(person='Нина',category='english',title='Английский'))],
                 category_key='english',replacement_scope={'date_from':'2026-10-12','date_to':'2026-10-18'})
        old=NS(person='Нина',category='Английский',category_key='english',source_type='template')
        different=NS(person='Нина',category='Велоспорт',category_key='bmx',source_type='template')
        with patch.dict(sys.modules,{'app.categories':categories}):
            self.assertTrue(replacement_removes_saved(batch,old,date(2026,10,12)))
            self.assertFalse(replacement_removes_saved(batch,old,date(2026,10,20)))
            self.assertFalse(replacement_removes_saved(batch,different,date(2026,10,12)))
            self.assertFalse(replacement_removes_saved(batch,NS(person='Тимур',category='english',category_key='english',source_type='event'),date(2026,10,12)))


class TelegramPreviewBehavior(unittest.TestCase):
    def make_preview(self, *, fail=False, bot_message=False):
        cancelled=[]; messages=[]; state={'warning_exc':False}
        async def fake_get_proposal(pid): return {'requester_user_id':321}
        async def fake_cancel(pid,uid): cancelled.append((pid,uid))
        async def fake_warnings(*a,**kw):
            if state['warning_exc']: raise RuntimeError('calendar error')
            return []
        async def answer(*args,**kwargs):
            messages.append((args,kwargs))
            if fail: raise RuntimeError('Telegram timeout')
        ns={'Message':object,'BatchProposalPayload':object,'InlineKeyboardMarkup':object,
            'datetime':datetime,'ZoneInfo':ZoneInfo,'settings':NS(family_timezone='Europe/Moscow'),
            'asyncio':asyncio,'log':NS(exception=lambda *_:None),
            'conflict_warnings':fake_warnings,'agenda_for_date':lambda _:[],
            'format_batch_proposal':lambda batch,max_lines='': 'Записей: 2',
            'confirm_keyboard':lambda pid,batch,scope_confirmed=False:'keyboard',
            'scope_is_creation':lambda raw:True,
            'get_proposal':fake_get_proposal,'cancel_proposal_atomic':fake_cancel}
        isolated_functions('app/main.py',['_conflict_notice','send_batch_preview'],ns)
        msg=NS(from_user=NS(id=9999 if bot_message else 321),answer=answer)
        return ns,msg,cancelled,messages,state

    def test_broken_calendar_yields_warning_not_exception(self):
        ns,msg,_,messages,state=self.make_preview()
        state['warning_exc']=True
        asyncio.run(ns['send_batch_preview'](msg,NS(items=[1],model_dump=lambda **kwargs:{}),proposal_id=45))
        self.assertIn('Проверка накладок временно недоступна',messages[0][0][0])

    def test_telegram_timeout_cancels_proposal_for_real_requester(self):
        ns,msg,cancelled,_,_=self.make_preview(fail=True,bot_message=True)
        with self.assertRaises(RuntimeError):
            asyncio.run(ns['send_batch_preview'](msg,NS(items=[1],model_dump=lambda **kwargs:{}),proposal_id=45))
        self.assertEqual(cancelled,[(45,321)])  # not bot sender 9999

    def test_choose_mode_does_not_warn_before_replacement_scope_known(self):
        ns,msg,_,messages,state=self.make_preview()
        state['warning_exc']=True
        asyncio.run(ns['send_batch_preview'](msg,NS(items=[1]),choice_keyboard='choose'))
        self.assertNotIn('Проверка накладок временно недоступна', messages[0][0][0])
        self.assertEqual(messages[0][1]['reply_markup'],'choose')


class FakeCursor:
    def __init__(self, cursor): self.cursor=cursor
    async def fetchall(self): return self.cursor.fetchall()
    async def fetchone(self): return self.cursor.fetchone()

class FakeConnection:
    def __init__(self,db): self.db=db
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def execute(self,sql,params=()): return FakeCursor(self.db.execute(sql,params))
    async def commit(self): self.db.commit()

class ChangePagingBehavior(unittest.TestCase):
    def test_page_through_large_change_window_and_resume(self):
        db=sqlite3.connect(':memory:')
        db.row_factory=sqlite3.Row
        db.executescript('''CREATE TABLE audit_log(id INTEGER PRIMARY KEY, created_at TEXT);
            CREATE TABLE notification_change_cursors(user_id INTEGER PRIMARY KEY,last_audit_id INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE notification_deliveries(user_id INTEGER,dedupe_key TEXT,status TEXT);''')
        db.executemany("INSERT INTO audit_log(id,created_at) VALUES(?,datetime('now'))",[(i,) for i in range(1,531)])
        db.commit()
        ns={'connection':lambda:FakeConnection(db)}
        isolated_functions('app/notifications.py',
            ['recent_audit_rows','read_change_cursor','advance_change_cursor','change_delivery_status'], ns)
        async def check():
            seen=[]
            for _ in range(4):
                cursor=await ns['read_change_cursor'](50)
                page=await ns['recent_audit_rows'](720,after_id=cursor,limit=200)
                seen.extend(int(row['id']) for row in page)
                if page: await ns['advance_change_cursor'](50,int(page[-1]['id']))
            self.assertEqual(seen,list(range(1,531)))
            self.assertEqual(await ns['read_change_cursor'](50),530)
            await ns['advance_change_cursor'](50,12)
            self.assertEqual(await ns['read_change_cursor'](50),530)
            self.assertEqual(await ns['change_delivery_status'](50,'change:5'),None)
        asyncio.run(check());db.close()

    def test_filter_people_categories(self):
        def person_category(row): return row['person'],row['category']
        ns={'Any':object,'audit_person_and_category':person_category,
            'category_key_for_value':lambda s:s}
        isolated_functions('app/notifications.py',['change_matches_preferences'],ns)
        f=ns['change_matches_preferences']
        self.assertTrue(f({'person':'Нина','category':'bmx'}, {'нина'}, {'bmx':{'digest_enabled':1}}))
        self.assertFalse(f({'person':'Тимур','category':'bmx'}, {'нина'}, {'bmx':{'digest_enabled':1}}))
        self.assertFalse(f({'person':'Нина','category':'bmx'}, {'нина'}, {'bmx':{'digest_enabled':0}}))


class SttConfigBehavior(unittest.TestCase):
    def test_upgrade_preserves_explicit_stt_options(self):
        from scripts.sideload_package import stt_patch
        self.assertEqual(stt_patch(True,'STT_ENABLED=false\nSTT_PYTHON=custom.exe\n','new.exe','new-model'),{})
        self.assertEqual(stt_patch(True,'STT_ENABLED=true\n','new.exe','new-model'),{})
        self.assertEqual(stt_patch(True,'BOT_TOKEN=dummy\n','new.exe','new-model'),{'STT_ENABLED':'true'})
        self.assertEqual(stt_patch(False,'','new.exe','new-model')['STT_PYTHON'],'new.exe')


if __name__=='__main__': unittest.main()
