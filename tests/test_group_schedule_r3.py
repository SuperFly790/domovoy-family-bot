"""R3 independent regressions: inline weekday/group, bounds, table and transactional duplicate."""
from __future__ import annotations
import ast
from datetime import datetime
from zoneinfo import ZoneInfo
import asyncio
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.group_schedule import has_calendar_bounds, looks_like_multigroup, select_slots
from app.models import IntentType
from app.categories import category_key_for_value

ROOT=Path(__file__).resolve().parents[1]


class InputRegressions(unittest.TestCase):
    def test_inline_day_without_colon_keeps_group(self):
        text='Пт Средняя группа 17:30-19:00 BMX\nСб Все группы 10:30-12:00 BMX+ОФП'
        result=select_slots(text,'средняя')
        self.assertEqual([(x.weekday,x.start,x.title,x.location) for x in result],
                         [(4,'17:30','BMX',None),(5,'10:30','BMX+ОФП',None)])

    def test_inline_day_location_preserved(self):
        text='Вс Спортивный комплекс: Все группы 10:00-12:00 BMX'
        self.assertEqual([(x.weekday,x.location) for x in select_slots(text,'средняя')],[(6,'Спортивный комплекс')])

    def test_no_false_positive_ordinary_discussion(self):
        self.assertFalse(looks_like_multigroup('BMX младшая группа, средняя группа, старшая группа'))
        self.assertTrue(looks_like_multigroup('Расписание BMX: младшая группа, средняя группа'))

    def test_calendar_bounds_fail_closed(self):
        for text in ('С 01.09 занятия', 'на каникулы', 'сентябрю 2026',
                     '2026–2027', 'до 15.05', 'на каникулах'):
            self.assertTrue(has_calendar_bounds(text),text)
        self.assertFalse(has_calendar_bounds('Пятница: Средняя группа 17:30-19:00 BMX'))

    def test_draft_keeps_source_inbox_id(self):
        source=(ROOT/'app/main.py').read_text(encoding='utf-8')
        tree=ast.parse(source)
        h=next(x for x in tree.body if isinstance(x,ast.AsyncFunctionDef) and x.name=='_handle_group_schedule')
        c=next(x for x in tree.body if isinstance(x,ast.AsyncFunctionDef) and x.name=='_try_continue_draft')
        hdump=ast.dump(h)
        cdump=ast.dump(c)
        self.assertIn("source_inbox_id",hdump)
        self.assertIn("source_inbox_id",cdump)
        self.assertIn("original_inbox_id",cdump)
        self.assertNotIn('тимур|нина',source)


class AsyncCursor:
    def __init__(self,c): self._cursor=c
    async def fetchone(self):return self._cursor.fetchone()
    async def fetchall(self):return self._cursor.fetchall()
    @property
    def lastrowid(self):return self._cursor.lastrowid

class AsyncDb:
    def __init__(self):
        self.raw=sqlite3.connect(':memory:')
        self.raw.row_factory=sqlite3.Row
        self.raw.execute('''CREATE TABLE schedule_templates (
          id INTEGER PRIMARY KEY, person_id INTEGER, category TEXT, category_key TEXT, title TEXT,
          weekday INTEGER, start_time TEXT, end_time TEXT, sequence_no INTEGER,
          valid_from TEXT, valid_until TEXT, week_parity TEXT DEFAULT 'all', timezone TEXT,
          suspend_on_school_holiday INTEGER, source TEXT, active INTEGER DEFAULT 1)''')
    async def execute(self,sql,params=()):return AsyncCursor(self.raw.execute(sql,params))


class DedupRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_prevented_in_transaction(self):
        source=(ROOT/'app/domain.py').read_text(encoding='utf-8')
        fn=next(x for x in ast.parse(source).body if isinstance(x,ast.AsyncFunctionDef)
                and x.name=='_apply_payload_tx')
        code=compile(ast.fix_missing_locations(ast.Module(body=[
            ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),fn],type_ignores=[])),
            '<domain>', 'exec')
        calls=[]
        async def person_id(name,db=None):return 7
        async def normalize_category(category,title=None,create_unknown=False,db=None):return ('bmx','BMX')
        async def audit(*args,**kwargs):calls.append('audit')
        scope={'get_settings':lambda:SimpleNamespace(family_timezone='Europe/Moscow'),
               'person_id':person_id, 'normalize_category':normalize_category,
               'IntentType':IntentType, 'datetime':datetime, 'ZoneInfo':ZoneInfo, 'category_key_for_value':category_key_for_value, '_weekdays':lambda intent:[4],
               'insert_audit_tx':audit,'__name__':'test'}
        exec(code,scope)
        db=AsyncDb()
        try:
            intent=SimpleNamespace(intent=IntentType.CREATE_RECURRING,person='Тимур',
                                   category='BMX',title='BMX',start_time='17:30',end_time='19:00',
                                   sequence_no=None,location=None,notes=None)
            payload=SimpleNamespace(validation_status='SAFE',intent=intent,
                                    resolved_date=None,resolved_valid_until=None)
            await scope['_apply_payload_tx'](db,payload,10,7)
            with self.assertRaisesRegex(ValueError,'уже существует'):
                await scope['_apply_payload_tx'](db,payload,11,7)
            count=db.raw.execute('SELECT COUNT(*) FROM schedule_templates').fetchone()[0]
            self.assertEqual(count,1)
            self.assertEqual(calls,['audit'])
        finally:
            db.raw.close()



class DraftOriginRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_followup_uses_original_document_inbox(self):
        main=ast.parse((ROOT/'app/main.py').read_text(encoding='utf-8'))
        fn=next(x for x in main.body if isinstance(x,ast.AsyncFunctionDef)
                and x.name=='_try_continue_draft')
        code=compile(ast.fix_missing_locations(ast.Module(body=[
            ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),fn
        ],type_ignores=[])),'<draft>','exec')
        seen=[]
        async def draft(*args):return dict(kind='group_schedule', source_text='Пт: Средняя группа 17:30-19:00 BMX',
                                           source_inbox_id=77,source_type='text')
        async def people():return ['Тимур','Нина']
        async def finish(message,inbox_id,source,person,group,source_type):
            seen.append((inbox_id,person,group));return True
        scope=dict(get_conversation_draft=draft,get_people=people,requested_owner=
                   __import__('app.group_schedule',fromlist=['requested_owner']).requested_owner,
                   looks_like_multigroup=looks_like_multigroup,
                   BatchSourceType=__import__('app.models',fromlist=['BatchSourceType']).BatchSourceType,
                   _complete_group_schedule=finish,__name__='test')
        exec(code,scope)
        message=SimpleNamespace(chat=SimpleNamespace(id=44),from_user=SimpleNamespace(id=123))
        self.assertTrue(await scope['_try_continue_draft'](message,'Тимур в средней группе',500))
        self.assertEqual(seen,[(77,'Тимур','средняя')])

if __name__=='__main__':unittest.main()
