"""Offline checks for time selection and removal of end-time on recurring occurrence.
No Telegram API and no production DB are touched.
"""
from __future__ import annotations

import ast
import asyncio
import json
import sqlite3
import unittest
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from app.manual_time_picker import normalize_time_choice, validate_time_choice, describe_time_choice

ROOT = Path(__file__).resolve().parents[1]


def load_fn(file: str, name: str, scope: dict):
    module = ast.parse((ROOT / file).read_text(encoding='utf-8'))
    fn = next(x for x in module.body if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef)) and x.name == name)
    fn.decorator_list = []
    exec(compile(ast.fix_missing_locations(ast.Module(body=[fn],type_ignores=[])),str(ROOT/file),'exec'), scope)
    return scope[name]


class PickerPure(unittest.TestCase):
    def test_time_parsing_and_dots(self):
        self.assertEqual(normalize_time_choice('16.40'), '16:40')
        self.assertEqual(normalize_time_choice('6:05'), '06:05')
        self.assertEqual(normalize_time_choice('23:59'), '23:59')
        self.assertIsNone(normalize_time_choice(''))
        for bad in ('24:01', '16:99', '16:4', '-3:20', 'x'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalize_time_choice(bad)

    def test_start_only_and_zero_both(self):
        self.assertIsNone(validate_time_choice('16:40', None))
        self.assertIsNone(validate_time_choice(None, None))
        self.assertEqual(describe_time_choice('16:40',None),'Начало: 16:40\nОкончание: —')

    def test_end_invalid_or_before_start_rejected(self):
        self.assertIsNotNone(validate_time_choice(None,'18:00'))
        self.assertIsNotNone(validate_time_choice('17:00','17:00'))
        self.assertIsNotNone(validate_time_choice('17:00','16:00'))

    def test_keyboard_offers_all_24_hours_and_60_minutes(self):
        class InlineKeyboardButton:
            def __init__(self, **kw): self.text=kw['text'];self.callback_data=kw['callback_data']
        class InlineKeyboardMarkup:
            def __init__(self, **kw): self.inline_keyboard=kw['inline_keyboard']
        scope={'InlineKeyboardButton':InlineKeyboardButton,'InlineKeyboardMarkup':InlineKeyboardMarkup}
        hours=load_fn('app/main.py','manual_time_hours_keyboard',scope)
        minutes=load_fn('app/main.py','manual_time_minutes_keyboard',scope)
        menu=load_fn('app/main.py','manual_time_picker_keyboard',scope)
        self.assertEqual([b.text for row in hours(15,'s').inline_keyboard[:-1] for b in row], [f'{i:02d}' for i in range(24)])
        self.assertEqual([b.text for row in minutes(15,'s',16,0).inline_keyboard[:-1] for b in row], [f'{i:02d}' for i in range(30)])
        self.assertEqual([b.text for row in minutes(15,'s',16,1).inline_keyboard[:-1] for b in row], [f'{i:02d}' for i in range(30,60)])
        self.assertTrue(any('Только начало' in b.text for row in menu(15,'16:40',None).inline_keyboard for b in row))
        self.assertTrue(all(len(b.callback_data) <= 64 for row in menu(15,'16:40',None).inline_keyboard for b in row))


class ACursor:
    def __init__(self, raw): self.raw=raw
    async def fetchone(self):return self.raw.fetchone()
    async def fetchall(self):return self.raw.fetchall()
    @property
    def rowcount(self):return self.raw.rowcount
    @property
    def lastrowid(self):return self.raw.lastrowid

class AsyncConn:
    def __init__(self,c):self.raw=c
    async def execute(self,query,args=()):return ACursor(self.raw.execute(query,args))
    async def commit(self): self.raw.commit()
    async def rollback(self): self.raw.rollback()


class PickerDatabase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        c=sqlite3.connect(':memory:',isolation_level=None)
        c.row_factory=sqlite3.Row
        c.executescript('''
        CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT, name_key TEXT);
        CREATE TABLE schedule_templates (id INTEGER PRIMARY KEY,person_id INTEGER,weekday INTEGER,active INTEGER,
            start_time TEXT,end_time TEXT,title TEXT,location TEXT,category TEXT,category_key TEXT,
            valid_from TEXT, valid_until TEXT);
        CREATE TABLE manual_edit_sessions (id INTEGER PRIMARY KEY, chat_id INTEGER,user_id INTEGER,person_id INTEGER,
            target_type TEXT,target_id INTEGER,target_date TEXT,status TEXT,pending_field TEXT,pending_json TEXT,
            expires_at TEXT);
        CREATE TABLE overrides (id INTEGER PRIMARY KEY,template_id INTEGER,original_date TEXT,action TEXT,
            new_date TEXT,new_start_time TEXT,new_end_time TEXT,title_override TEXT,location_override TEXT,
            category_override TEXT,source TEXT,UNIQUE(template_id,original_date));
        INSERT INTO people VALUES (1,'Тимур','тимур');
        INSERT INTO schedule_templates (id,person_id,weekday,active,start_time,end_time,title,category,category_key)
        VALUES(100,1,4,1,'17:30','19:00','BMX','BMX','bmx');
        INSERT INTO manual_edit_sessions VALUES (55,987,123,1,'template',100,'2026-10-16','open',NULL,NULL,
            datetime('now','+60 minutes'));
        ''')
        c.executescript("""
        ALTER TABLE people ADD COLUMN active INTEGER DEFAULT 1;
        ALTER TABLE schedule_templates ADD COLUMN sequence_no INTEGER;
        ALTER TABLE schedule_templates ADD COLUMN week_parity TEXT DEFAULT 'all';
        ALTER TABLE schedule_templates ADD COLUMN suspend_on_school_holiday INTEGER DEFAULT 0;
        CREATE TABLE events (id INTEGER PRIMARY KEY,person_id INTEGER,category TEXT,category_key TEXT,
            title TEXT,event_date TEXT,end_date TEXT,start_time TEXT,end_time TEXT,location TEXT,sequence_no INTEGER,
            status TEXT,deleted_at TEXT);
        """)
        self.raw=c
        self.conn=AsyncConn(c)
        @asynccontextmanager
        async def connection():yield self.conn
        self.connection=connection
        self.audit=[]
        async def insert_audit_tx(db,actor,action,target_kind,target_id,after,before=None):
            self.audit.append((actor,action,after,before))
        scope={'__name__':'app.db','__package__':'app','connection':connection,'json':json,'date':date,'datetime':datetime,'timedelta':timedelta,
               'insert_audit_tx':insert_audit_tx,
               'get_settings':lambda:SimpleNamespace(ai_edit_v0811_enabled=False)}
        self.load_state=load_fn('app/db.py','get_manual_edit_session',scope)
        self.save_state=load_fn('app/db.py','set_manual_time_picker_state',scope)
        self.stage=load_fn('app/db.py','set_manual_edit_pending',scope)
        self.apply=load_fn('app/db.py','apply_manual_edit_atomic',scope)
        self.snapshot=load_fn('app/db.py','manual_target_snapshot',scope)
        # Execute the actual agenda renderer with an isolated SQLite fixture.
        agenda_tree=ast.parse((ROOT/'app/agenda.py').read_text(encoding='utf-8'))
        cls=next(n for n in agenda_tree.body if isinstance(n,ast.ClassDef) and n.name=='AgendaItem')
        agenda_scope={'dataclass':dataclass,'date':date,'connection':connection,
                      'asynccontextmanager':asynccontextmanager,
                      '_is_school_holiday':lambda *a,**kw: asyncio.sleep(0, result=False),
                      '_school_holiday_person_ids':lambda *a,**kw: asyncio.sleep(0,result=set()),
                      '_date_in_range':lambda *a,**kw:True,
                      '_parity_matches':lambda *a,**kw:True,
                      'category_key_for_value':lambda v:'bmx'}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[cls],type_ignores=[])),str(ROOT/'app/agenda.py'),'exec'),agenda_scope)
        helper = next(node for node in agenda_tree.body
                      if isinstance(node, ast.AsyncFunctionDef) and node.name == '_use_calendar_db')
        exec(compile(ast.fix_missing_locations(ast.Module(body=[helper], type_ignores=[])),
                     str(ROOT/'app/agenda.py'), 'exec'), agenda_scope)
        self.agenda=load_fn('app/agenda.py','agenda_for_date',agenda_scope)

    async def asyncTearDown(self):self.raw.close()

    async def test_state_is_scoped_to_user_and_lasts_between_callbacks(self):
        self.assertFalse(await self.save_state(55,chat_id=987,user_id=999,start_time='16:40',end_time=None,reset=True))
        self.assertTrue(await self.save_state(55,chat_id=987,user_id=123,start_time='17:30',end_time='19:00',reset=True))
        session=await self.load_state(55,chat_id=987,user_id=123)
        self.assertEqual(session['pending']['start_time'],'17:30')
        self.assertEqual(session['status'],'time_picker')
        self.assertTrue(await self.save_state(55,chat_id=987,user_id=123,start_time='16:40',end_time=None))
        session=await self.load_state(55,chat_id=987,user_id=123)
        self.assertIsNone(session['pending']['end_time'])

    async def test_only_start_persists_in_template_and_snapshot(self):
        await self.save_state(55,chat_id=987,user_id=123,start_time='16:40',end_time=None,reset=True)
        self.assertTrue(await self.stage(55,chat_id=987,user_id=123,field_name='time',changes={'start_time':'16:40','end_time':None}))
        after=await self.apply(55,chat_id=987,user_id=123,action='update')
        self.assertEqual(after['start_time'],'16:40')
        self.assertIsNone(after['end_time'])
        ov=self.raw.execute('SELECT new_start_time,new_end_time FROM overrides').fetchone()
        self.assertEqual(ov['new_start_time'],'16:40')
        self.assertEqual(ov['new_end_time'],'')
        snap=await self.snapshot(target_type='template',target_id=100,target_date='2026-10-16',person_id_value=1)
        self.assertEqual(snap['start_time'],'16:40')
        self.assertIsNone(snap['end_time'])
        # Actual agenda_for_date must not restore the template's old 19:00.
        result=await self.agenda(date(2026,10,16),'Тимур')
        self.assertEqual(len(result),1)
        self.assertEqual(result[0].start_time,'16:40')
        self.assertIsNone(result[0].end_time)
        # The original weekly series stays unchanged on other dates.
        future=await self.agenda(date(2026,10,23),'Тимур')
        self.assertEqual((future[0].start_time,future[0].end_time),('17:30','19:00'))
        self.assertEqual(len(self.audit),1)
        with self.assertRaises(ValueError):
            await self.apply(55,chat_id=987,user_id=123,action='update')

    async def test_no_time_both_overrides_template(self):
        await self.save_state(55,chat_id=987,user_id=123,start_time=None,end_time=None,reset=True)
        self.assertTrue(await self.stage(55,chat_id=987,user_id=123,field_name='time',changes={'start_time':None,'end_time':None}))
        after=await self.apply(55,chat_id=987,user_id=123,action='update')
        self.assertIsNone(after['start_time'])
        self.assertIsNone(after['end_time'])
        snap=await self.snapshot(target_type='template',target_id=100,target_date='2026-10-16',person_id_value=1)
        self.assertIsNone(snap['start_time'])
        self.assertIsNone(snap['end_time'])
        agenda=await self.agenda(date(2026,10,16),'Тимур')
        self.assertIsNone(agenda[0].start_time)
        self.assertIsNone(agenda[0].end_time)


class PickerCallback(unittest.IsolatedAsyncioTestCase):
    async def test_picker_select_and_preview_use_human_id(self):
        class Message:
            chat=SimpleNamespace(id=432,type='private')
            from_user=SimpleNamespace(id=987654321) # bot ID, not actor!
            async def edit_text(self,*args,**kwargs):pass
        class Callback:
            from_user=SimpleNamespace(id=123)
            message=Message()
            data='medit:t:42:set:s:16:40'
            def __init__(self):self.messages=[]
            async def answer(self,text=None,show_alert=False):self.messages.append((text,show_alert))
        cb=Callback()
        session={'status':'time_picker','pending_field':'time','pending':{'start_time':'17:00','end_time':'18:00'}}
        saves=[];previews=[]
        async def get_manual_edit_session(sid,*,chat_id,user_id):
            self.assertEqual((sid,chat_id,user_id),(42,432,123))
            return session
        async def save(sid,**kwargs):
            saves.append((sid,kwargs));return True
        async def display(message,sid,start,end):previews.append((sid,start,end))
        async def stage(sid,**kwargs):
            saves.append(('stage',kwargs));return True
        scope={'authorized':lambda uid:uid==123,'settings':SimpleNamespace(allow_group_chats=False,family_timezone='Europe/Moscow',ai_edit_v0811_enabled=False),
               'datetime':datetime,'ZoneInfo':__import__('zoneinfo').ZoneInfo,'get_manual_edit_session':get_manual_edit_session,
               'set_manual_time_picker_state':save,'show_manual_time_picker':display,
               'set_manual_edit_pending':stage,'validate_time_choice':validate_time_choice,'describe_time_choice':describe_time_choice,
               'manual_edit_confirm_keyboard':lambda sid:None,
               'clear_conversation_draft':lambda *a,**kw: None,
               'get_conversation_draft':lambda *a,**kw:asyncio.sleep(0,result=None)}
        fn=load_fn('app/main.py','manual_edit_callback',scope)
        await fn(cb)
        self.assertEqual(previews,[(42,'16:40','18:00')])
        self.assertEqual(saves[0][1]['user_id'],123)
        cb.data='medit:t:42:preview'
        session['pending']={'start_time':'16:40','end_time':None}
        await fn(cb)
        self.assertEqual(saves[-1][0],'stage')
        self.assertEqual(saves[-1][1]['changes'],{'start_time':'16:40','end_time':None})

    async def test_end_before_start_rejected(self):
        class Message:
            chat=SimpleNamespace(id=432,type='private')
            async def edit_text(self,*a,**k):raise AssertionError('Preview should be rejected')
        class Callback:
            from_user=SimpleNamespace(id=123)
            message=Message()
            data='medit:t:42:preview'
            def __init__(self):self.alert=None
            async def answer(self,msg=None,show_alert=False):self.alert=(msg,show_alert)
        cb=Callback()
        async def get_session(*a,**k):return {'status':'time_picker','pending_field':'time','pending':{'start_time':'18:00','end_time':'16:00'}}
        scope={'authorized':lambda uid:True,'settings':SimpleNamespace(allow_group_chats=False,family_timezone='Europe/Moscow',ai_edit_v0811_enabled=False),
               'datetime':datetime,'ZoneInfo':__import__('zoneinfo').ZoneInfo,
               'get_manual_edit_session':get_session,'validate_time_choice':validate_time_choice,
               'get_conversation_draft':lambda *a,**kw:asyncio.sleep(0,result=None)}
        fn=load_fn('app/main.py','manual_edit_callback',scope)
        await fn(cb)
        self.assertTrue(cb.alert[1]);self.assertIn('позже',cb.alert[0])

if __name__=='__main__': unittest.main()
